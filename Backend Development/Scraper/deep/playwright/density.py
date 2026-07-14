"""
DOM density-based generic comment extractor.

Used as the fallback inside `extract_comments_from_page` when the
schema-based selectors (`COMMENT_SELECTORS` in core.py — `[itemprop=review]`,
`[data-review-id]`, BV review classes) yield zero candidates. Most blogs,
forums, independent storefronts, and SaaS review widgets don't expose
those structured selectors but DO render comments as a repeating sibling
group — same parent, same tag/className shape, similar text length, often
with an author / timestamp signal nearby. This extractor finds the densest
such group and returns its members as candidate comments.

Implementation notes:
- All work happens in one `page.evaluate(...)` call so the DOM walk doesn't
  pay one Playwright IPC round-trip per element. Result is a list of
  plain-JS dicts which the caller then passes through the same
  `parse_review_fields` pipeline as the schema path.
- Cluster scoring favors larger groups, presence of time/author signals,
  and reasonable text length. Decorative repeating widgets (image grids,
  navigation cards) score low because they have little body text and no
  author/time markers.
- Hard caps: clusters smaller than 3 are ignored; per-element text >= 30
  and <= 6000 characters; cluster size capped at 200 to avoid pathological
  pages with thousands of repeated nodes.
"""

from __future__ import annotations

import logging
from typing import Any

from playwright.async_api import Page


logger = logging.getLogger(__name__)


def _density_debug(event: str, **fields: Any) -> None:
    logger.info("[DENSITY DEBUG][%s] %s", event, fields)


# JavaScript executed in the page context. Returns a list of dicts shaped
# like { text, author, timestamp, likes }. Kept as a single string so the
# Python side just routes the result.
_DENSITY_JS = r"""
() => {
    const MIN_TEXT = 30;
    const MAX_TEXT = 6000;
    const MIN_CLUSTER_SIZE = 3;
    const MAX_CLUSTER_SIZE = 200;

    const TIME_RE = /\b(\d+\s*(?:second|minute|hour|day|week|month|year)s?\s+ago|today|yesterday|just now|\d+\s*(?:分钟|小时|天|周|个月|年)前|昨天|今天|刚刚)\b/i;
    const AUTHOR_HINT_RE = /author|user|byline|reviewer|poster|by\b/i;
    const TIME_HINT_RE = /time|date|datetime|posted|created/i;

    const SKIP_TAG_NAMES = new Set([
        'SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE',
        'NAV', 'HEADER', 'FOOTER', 'ASIDE',
        'OPTION', 'SELECT', 'INPUT', 'TEXTAREA', 'BUTTON',
    ]);

    const clusterMap = new Map();

    function clusterSig(el) {
        // Prefer a stable shape signature: tagName + first non-numeric class
        // token. Pure-className-string is too volatile (utility-CSS sites
        // often use 30+ classes per node).
        const tag = el.tagName;
        const cls = (el.className && typeof el.className === 'string')
            ? el.className.trim()
            : '';
        if (!cls) return tag;
        const tokens = cls.split(/\s+/).filter(Boolean);
        // Drop common utility tokens that don't differentiate clusters.
        const meaningful = tokens.find(t =>
            !/^(?:flex|grid|block|inline|hidden|visible|relative|absolute|w-|h-|p-|m-|text-|bg-|border-|rounded|shadow)/i.test(t)
        );
        return meaningful ? `${tag}.${meaningful}` : tag;
    }

    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT);
    while (walker.nextNode()) {
        const el = walker.currentNode;
        if (SKIP_TAG_NAMES.has(el.tagName)) continue;

        const parent = el.parentElement;
        if (!parent) continue;

        const text = (el.innerText || '').trim();
        if (text.length < MIN_TEXT || text.length > MAX_TEXT) continue;

        const sig = clusterSig(el);
        const key = parent;  // use parent element identity as the bucket
        if (!clusterMap.has(key)) clusterMap.set(key, new Map());
        const bySig = clusterMap.get(key);
        if (!bySig.has(sig)) bySig.set(sig, []);
        const arr = bySig.get(sig);
        if (arr.length < MAX_CLUSTER_SIZE) arr.push(el);
    }

    let best = null;
    let bestScore = 0;

    clusterMap.forEach((bySig) => {
        bySig.forEach((els) => {
            if (els.length < MIN_CLUSTER_SIZE) return;

            // Score = log-ish size + author/time signal bonuses (sampled
            // on the first few elements; full scan is wasteful).
            let score = els.length;
            const sample = els.slice(0, Math.min(els.length, 6));
            let timeHits = 0;
            let authorHits = 0;
            for (const el of sample) {
                const t = el.innerText || '';
                if (TIME_RE.test(t)) { timeHits += 1; continue; }
                if (el.querySelector('time, [datetime]')) { timeHits += 1; continue; }
                // class/attribute hints near children
                let nestedTime = false;
                let nestedAuthor = false;
                const innerEls = el.querySelectorAll('*');
                for (let i = 0; i < Math.min(innerEls.length, 12); i++) {
                    const child = innerEls[i];
                    const cls = (typeof child.className === 'string') ? child.className : '';
                    if (!nestedTime && (TIME_HINT_RE.test(cls) || child.tagName === 'TIME')) nestedTime = true;
                    if (!nestedAuthor && AUTHOR_HINT_RE.test(cls)) nestedAuthor = true;
                    if (nestedTime && nestedAuthor) break;
                }
                if (nestedTime) timeHits += 1;
                if (nestedAuthor) authorHits += 1;
            }

            // Need at least one author OR time signal across the sample —
            // a repeated structure with neither is almost certainly a
            // navigation grid, image gallery, or related-products list.
            if (timeHits + authorHits === 0) return;

            score += timeHits * 3 + authorHits * 2;

            if (score > bestScore) {
                bestScore = score;
                best = els;
            }
        });
    });

    if (!best) return [];

    function pickAuthor(el) {
        const sel = el.querySelector('[itemprop="author"], [class*="author" i], [class*="user" i], [data-testid*="author" i]');
        if (sel) return (sel.innerText || '').trim().slice(0, 200);
        return null;
    }
    function pickTimestamp(el) {
        const time = el.querySelector('time[datetime]');
        if (time && time.getAttribute('datetime')) {
            return time.getAttribute('datetime');
        }
        const sel = el.querySelector('time, [class*="time" i], [class*="date" i]');
        if (sel) return (sel.innerText || '').trim().slice(0, 200);
        const m = (el.innerText || '').match(TIME_RE);
        return m ? m[0] : null;
    }
    function pickLikes(el) {
        const sel = el.querySelector('[class*="like" i], [class*="helpful" i], [class*="vote" i]');
        if (!sel) return null;
        const t = (sel.innerText || '').trim();
        return t || null;
    }

    return best.map((el) => ({
        text: (el.innerText || '').trim().slice(0, MAX_TEXT),
        author: pickAuthor(el),
        timestamp: pickTimestamp(el),
        likes_text: pickLikes(el),
    }));
}
"""


async def extract_by_density(page: Page, max_comments: int) -> list[dict[str, Any]]:
    """
    Run the density heuristic in the page context. Returns plain-text dicts
    (not yet passed through `parse_review_fields`); caller is responsible
    for applying its standard sanitization / dedup.
    """
    try:
        candidates = await page.evaluate(_DENSITY_JS)
    except Exception as exc:
        _density_debug("evaluate_failed", error_type=type(exc).__name__, error=str(exc))
        return []

    if not candidates:
        _density_debug("no_cluster_found")
        return []

    _density_debug(
        "cluster_picked",
        cluster_size=len(candidates),
        sample_text=(candidates[0].get("text") or "")[:120] if candidates else "",
    )

    # Cap before returning — caller will dedup, but no point in returning
    # 200 dicts when the caller wants 30.
    return candidates[: max(max_comments * 2, max_comments + 10)]
