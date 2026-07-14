"""
Generic website normal/basic scraping helpers.

This module is the generic orchestration layer. The extraction policy follows
the same lessons as the platform-specific parsers:

1. Prefer structured data and repeated leaf cards.
2. Never treat a thread/list/root container as one comment.
3. Only use smart fallback when we have a comment surface anchor.
4. Finalize by text-first dedupe and aggregation/UI pruning.
"""

from __future__ import annotations

import re
from collections import Counter

from bs4 import BeautifulSoup

from ...config.scraper_models import CommentItem
from ...utils.scraper_utils import apply_rank, clean_text, dedupe_comments
from .generic_common import (
    generic_debug as _generic_debug,
    looks_like_aggregated_thread_text,
    looks_like_navigation_or_taxonomy_text,
    looks_like_profile_or_action_bundle,
    looks_like_promotional_or_ui_text,
)
from .generic_selector import extract_generic_selector_comments as _extract_generic_selector_comments
from .generic_structured import extract_generic_structured_comments as _extract_generic_structured_comments
from .generic_template import extract_generic_template_comments as _extract_generic_template_comments


def scrape_generic_structured_only(
    html: str,
    max_comments: int = 100,
) -> list[CommentItem]:
    """Fast fallback: structured (JSON-LD / microdata / inline html) +
    selector paths only.

    The full `scrape_generic_comments` runs an additional template-
    detection pass that scores every repeating DOM subtree on the page
    via `engagement_probe`. On large e-commerce pages (BestBuy product
    pages exceed 2.8 MB of HTML with deep navigation menus, breadcrumbs,
    promotional widgets, comparison rails, ...) that pass walks dozens
    of unrelated subtrees, taking 1–2 minutes wall-clock.

    For platforms that emit JSON-LD reviews by default (BestBuy, Amazon,
    Google Reviews, Booking, ...) the structured path alone usually
    surfaces enough reviews to drive analysis. This function exposes
    that path as an explicit fast fallback so the dispatcher can choose
    "fast and good enough" instead of "thorough but 2 minutes".

    Returns the same `CommentItem` shape as `scrape_generic_comments`
    so the dispatcher swap is a one-line change.
    """
    soup = BeautifulSoup(html or "", "html.parser")

    structured_comments = _extract_generic_structured_comments(
        html or "",
        max_comments=max_comments,
        looks_like_promotional_or_ui_text=looks_like_promotional_or_ui_text,
        looks_like_aggregated_thread_text=looks_like_aggregated_thread_text,
    )
    selector_comments = _extract_generic_selector_comments(soup, max_comments=max_comments)

    combined = dedupe_comments(structured_comments + selector_comments)
    combined = _finalize_generic_candidates(combined)

    _generic_debug(
        "structured_only_result",
        structured_count=len(structured_comments),
        selector_count=len(selector_comments),
        final_count=len(combined[:max_comments]),
        sample=[clean_text(comment.text)[:120] for comment in combined[:3]],
    )
    return apply_rank(combined[:max_comments])


def scrape_generic_comments(html: str, max_comments: int = 100) -> list[CommentItem]:
    soup = BeautifulSoup(html or "", "html.parser")

    structured_comments = _extract_generic_structured_comments(
        html or "",
        max_comments=max_comments,
        looks_like_promotional_or_ui_text=looks_like_promotional_or_ui_text,
        looks_like_aggregated_thread_text=looks_like_aggregated_thread_text,
    )
    template_comments = _extract_generic_template_comments(soup, max_comments=max_comments)
    selector_comments = _extract_generic_selector_comments(soup, max_comments=max_comments)
    smart_comments_raw: list[CommentItem] = []
    smart_comments: list[CommentItem] = []

    desired_floor = min(max_comments, 10)
    combined = dedupe_comments(structured_comments + template_comments + selector_comments)
    combined = _finalize_generic_candidates(combined)

    has_strong_anchor = _has_strong_comment_anchor(structured_comments, template_comments, selector_comments)
    page_has_comment_surface = _page_has_comment_surface(soup)
    # When the selector path has already locked onto explicit review-card roots
    # (Bazaarvoice, microdata Review, etc.), running smart_detect to top up
    # towards desired_floor only invites navigation menus / recommendation
    # widgets / accessory blocks to leak in. The structured extraction is the
    # source of truth on these pages.
    has_explicit_review_card = any(
        bool((comment.metadata or {}).get("explicit_review_card"))
        for comment in combined
    )
    # Smart fallback is intentionally gated. In previous generic versions, blind
    # smart fallback caused navigation/product/ads to be sent to the model. We
    # now allow it only when either a stronger extractor has already anchored the
    # comment area, or the page itself exposes obvious review/comment roots and
    # stronger paths returned nothing.
    should_run_smart = (
        (has_strong_anchor and len(combined) < desired_floor and not has_explicit_review_card)
        or (not combined and page_has_comment_surface)
    )

    if should_run_smart:
        from ...utils.smart_detect import smart_detect_comments

        smart_comments_raw = smart_detect_comments(soup, max_comments)
        smart_comments = _filter_generic_smart_comments(smart_comments_raw)
        combined = dedupe_comments(combined + _filter_smart_comments_against_anchor_texts(smart_comments, combined))
        combined = _finalize_generic_candidates(combined)

    _generic_debug(
        "final_result",
        structured_count=len(structured_comments),
        template_count=len(template_comments),
        smart_raw_count=len(smart_comments_raw),
        smart_count=len(smart_comments),
        smart_ran=should_run_smart,
        page_has_comment_surface=page_has_comment_surface,
        has_strong_anchor=has_strong_anchor,
        selector_count=len(selector_comments),
        final_count=len(combined[:max_comments]),
        sample=[clean_text(comment.text)[:120] for comment in combined[:3]],
    )
    return apply_rank(combined[:max_comments])


def _page_has_comment_surface(soup: BeautifulSoup) -> bool:
    for selector in (
        "[data-review-id]",
        "[data-bv-review-id]",
        "[itemtype*='Review' i]",
        "[itemtype*='Comment' i]",
        "[data-testid*='review' i]",
        "[data-testid*='comment' i]",
        "[class*='review' i]",
        "[class*='comment' i]",
        "[id*='reviews' i]",
        "[id*='comments' i]",
    ):
        if soup.select_one(selector):
            return True

    text = clean_text(soup.get_text(" ", strip=True)).lower()[:5000]
    return bool(re.search(r"\b(?:customer reviews?|reviews?|comments?|replies|discussion)\b", text))


def _finalize_generic_candidates(comments: list[CommentItem]) -> list[CommentItem]:
    comments = _dedupe_generic_text_first(comments)
    filtered: list[CommentItem] = []
    rejected_reasons: Counter[str] = Counter()

    for comment in comments:
        text = clean_text(comment.text)
        if not text:
            rejected_reasons["empty"] += 1
            continue
        if looks_like_aggregated_thread_text(text):
            rejected_reasons["aggregated_thread"] += 1
            continue
        if looks_like_promotional_or_ui_text(text):
            rejected_reasons["promotional_or_ui"] += 1
            continue
        if looks_like_navigation_or_taxonomy_text(text):
            rejected_reasons["navigation_or_taxonomy"] += 1
            continue
        filtered.append(comment)

    filtered = _prune_over_aggregated_comments(filtered)

    if rejected_reasons:
        _generic_debug("final_filter", rejected_reasons=dict(rejected_reasons.most_common(8)))

    return filtered


def _filter_smart_comments_against_anchor_texts(
    smart_comments: list[CommentItem],
    anchored_comments: list[CommentItem],
) -> list[CommentItem]:
    anchored_texts = [_normalize_generic_dedupe_key(comment.text) for comment in anchored_comments if clean_text(comment.text)]
    filtered: list[CommentItem] = []
    for comment in smart_comments:
        text_key = _normalize_generic_dedupe_key(comment.text)
        if not text_key:
            continue
        if any(
            (len(text_key) >= 32 and text_key in anchor)
            or (len(anchor) >= 32 and anchor in text_key)
            for anchor in anchored_texts
        ):
            continue
        filtered.append(comment)
    return filtered


def _filter_generic_smart_comments(comments: list[CommentItem]) -> list[CommentItem]:
    filtered: list[CommentItem] = []
    rejected_sample: list[dict[str, str]] = []
    rejected_reasons: Counter[str] = Counter()

    for comment in comments:
        text = clean_text(comment.text)
        if not text:
            rejected_reasons["empty_text"] += 1
            continue

        lowered = text.lower()
        reason = None
        if looks_like_profile_or_action_bundle(lowered):
            reason = "profile_or_action_bundle"
        elif looks_like_aggregated_thread_text(text):
            reason = "aggregated_thread_text"
        elif looks_like_navigation_or_taxonomy_text(text):
            reason = "navigation_or_taxonomy_text"
        elif looks_like_promotional_or_ui_text(text):
            reason = "promotional_or_ui_text"
        elif "premium profile" in lowered:
            reason = "premium_profile_marker"
        elif "open to work" in lowered:
            reason = "open_to_work_marker"
        elif re.search(r"\b(?:1st|2nd|3rd\+?)\b", lowered) and len(text.split()) <= 8:
            reason = "connection_degree_header"
        elif re.search(r"\b(top voice|community top voice)\b", lowered):
            reason = "profile_badge_marker"
        elif len(text.split()) <= 5 and not re.search(r"[.!?。！？\u4e00-\u9fff]", text):
            reason = "too_short_header_like"

        if reason:
            rejected_reasons[reason] += 1
            if len(rejected_sample) < 5:
                rejected_sample.append({"text_preview": text[:120], "reason": reason})
            continue

        filtered.append(comment)

    _generic_debug(
        "smart_filter",
        raw_count=len(comments),
        filtered_count=len(filtered),
        rejected_reasons=dict(rejected_reasons.most_common(8)),
        rejected_sample=rejected_sample,
        sample=[clean_text(comment.text)[:120] for comment in filtered[:3]],
    )
    return filtered


def _normalize_generic_dedupe_key(text: str) -> str:
    key = clean_text(text).lower()
    key = re.sub(r"https?://\S+|www\.\S+", "", key)
    key = re.sub(r"[@#]\w+", "", key)
    # Strip a trailing UI suffix when its shape is unambiguous. The previous
    # version used `\b(?:reply|replies|like|likes|share|report|copy link|...)
    # \b.*$` which collapsed any prose containing those common English words
    # into the same dedupe key (e.g. "I really like X" and "I really like Y"
    # both normalised to "i really" and merged as duplicates).
    key = re.sub(
        r"\s+(?:"
        r"\d[\d,]*(?:\.\d+)?\s*[kmb]?\s+(?:likes?|replies?|comments?|views?|shares?)\b"
        r"|view\s+(?:all\s+\d[\d,]*(?:\.\d+)?\s*[kmb]?\s+)?repl(?:y|ies)\b"
        r"|copy\s+link\b"
        r"|show\s+more\b"
        r"|read\s+more\b"
        r"|see\s+more\b"
        r")[\s\S]*$",
        "",
        key,
    )
    key = re.sub(r"\s+", " ", key).strip(" .,!?:;|/·•")
    return key


def _dedupe_generic_text_first(comments: list[CommentItem]) -> list[CommentItem]:
    best_by_text: dict[str, CommentItem] = {}

    def richness(comment: CommentItem) -> tuple[int, int, int, int]:
        author = 1 if clean_text((comment.user or {}).get("display_name") or "") else 0
        timestamp = 1 if clean_text(comment.timestamp or "") else 0
        likes = int(comment.likes or 0)
        source = str((comment.metadata or {}).get("source") or "")
        source_rank = {
            "template": 4,
            "selector": 3,
            "json-ld": 3,
            "microdata": 3,
            "html-parser": 2,
            "smart": 1,
        }.get(source, 0)
        return (author + timestamp, likes, source_rank, len(clean_text(comment.text)))

    for comment in comments:
        key = _normalize_generic_dedupe_key(comment.text)
        if not key:
            continue
        existing = best_by_text.get(key)
        if existing is None or richness(comment) > richness(existing):
            best_by_text[key] = comment

    comments_by_key = list(best_by_text.items())
    pruned: dict[str, CommentItem] = {}
    for key, comment in comments_by_key:
        keep = True
        for other_key, other_comment in comments_by_key:
            if key == other_key:
                continue
            if len(key) < 24 or len(other_key) < 24:
                continue
            if key in other_key and richness(comment) <= richness(other_comment):
                keep = False
                break
        if keep:
            pruned[key] = comment

    return list(pruned.values())


def _has_strong_comment_anchor(
    structured_comments: list[CommentItem],
    template_comments: list[CommentItem],
    selector_comments: list[CommentItem],
) -> bool:
    if selector_comments or structured_comments:
        return True

    for comment in template_comments:
        text = clean_text(comment.text)
        if not text:
            continue
        if looks_like_navigation_or_taxonomy_text(text):
            continue
        if looks_like_promotional_or_ui_text(text):
            continue
        author = clean_text((comment.user or {}).get("display_name") or "")
        if author or clean_text(comment.timestamp or "") or int(comment.likes or 0) > 0:
            return True
        if len(text.split()) >= 12 and any(punct in text for punct in ".!?。！？"):
            return True

    return False


def _prune_over_aggregated_comments(comments: list[CommentItem]) -> list[CommentItem]:
    if len(comments) < 2:
        return comments

    kept: list[CommentItem] = []
    texts = [clean_text(comment.text) for comment in comments]
    keys = [_normalize_generic_dedupe_key(comment.text) for comment in comments]

    for idx, comment in enumerate(comments):
        text = texts[idx]
        key = keys[idx]
        if not key:
            continue

        contained_count = 0
        for other_idx, other_key in enumerate(keys):
            if idx == other_idx:
                continue
            if len(other_key) < 24:
                continue
            if other_key in key:
                contained_count += 1
            if contained_count >= 2:
                break

        if contained_count >= 2:
            continue

        contains_single_comment_plus_metadata = False
        for other_idx, other_key in enumerate(keys):
            if idx == other_idx:
                continue
            if len(other_key) < 24:
                continue
            if other_key in key and len(key) > len(other_key) + 4:
                lowered = text.lower()
                # Markers must be unambiguous review-card metadata phrases.
                # Bare "like" / "reply" / "author" / "user" / "helpful" /
                # "reviewed" / "u/" all false-positive on normal prose
                # (e.g. "the author of this book", "I would reply", "I like
                # comments helpful", "reviewed the article", "/u/foo").
                if any(marker in lowered for marker in (
                    "verified purchase",
                    "found this helpful",
                    "people found this helpful",
                    "reviewed in ",
                    "reviewed on ",
                    "out of 5 stars",
                )):
                    contains_single_comment_plus_metadata = True
                    break

        if contains_single_comment_plus_metadata:
            continue
        if looks_like_promotional_or_ui_text(text):
            continue

        kept.append(comment)

    return kept
