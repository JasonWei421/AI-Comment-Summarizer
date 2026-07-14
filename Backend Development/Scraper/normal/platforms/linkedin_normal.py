"""
LinkedIn-specific normal/basic scraping helpers.

LinkedIn post pages often render each visible comment as a profile header,
comment body, and action row inside ``section.comment``. Generic extraction can
mistake that full card for a profile/action bundle, so this parser reads the
body node directly and treats the header/actions as metadata only.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from bs4 import BeautifulSoup, Tag

from ...config.scraper_models import CommentItem
from ...utils.scraper_utils import (
    apply_rank,
    clean_text,
    dedupe_comments,
    looks_like_comment,
    normalize_timestamp,
    parse_compact_number,
)
from ...utils.smart_detect import smart_detect_comments

logger = logging.getLogger(__name__)


def _linkedin_debug(stage: str, **fields: Any) -> None:
    logger.info("[SCRAPER DEBUG][linkedin_%s] %s", stage, fields)


LINKEDIN_COMMENT_ROOT_SELECTORS = (
    # Embed / public-share view (legacy)
    "section.comment",
    "article section.comment",
    "[class~='comment'][class*='comment-with-action' i]",
    "[class*='comment-with-action' i]",
    # Logged-in feed view (older non-obfuscated build, kept for fallback)
    "article.comments-comment-entity",
    "div.comments-comment-entity",
    "[class*='comments-comment-entity' i]",
    ".comments-comment-item",
    "[class*='comments-comment-item' i]",
    # Logged-in feed view (current obfuscated build, ~late 2025+)
    # All visible class names are hashed (e.g. `_4dfc23fc`) so we anchor on
    # the React-renderer's stable `componentkey` attribute. The
    # `replaceableComment_<urn>` value is set per-comment by the feed
    # framework and survives class-name reshuffles.
    "[componentkey^='replaceableComment_']",
    "[componentkey*='replaceableComment_urn:li:comment']",
)

LINKEDIN_TEXT_SELECTORS = (
    # Embed / public-share view
    ".comment__body .attributed-text-segment-list__content",
    ".comment__body [class*='attributed-text' i]",
    ".comment__body p",
    ".comment__body span[dir='ltr']",
    ".comment__body",
    # Logged-in feed view (older non-obfuscated)
    ".comments-comment-item__main-content .attributed-text-segment-list__content",
    ".comments-comment-item-content-body .attributed-text-segment-list__content",
    ".comments-comment-meta__description .attributed-text-segment-list__content",
    ".update-components-text .attributed-text-segment-list__content",
    "[class*='comments-comment-item__main-content' i]",
    "[class*='comments-comment-item-content-body' i]",
    # Logged-in feed view (obfuscated build) — anchor on stable component
    # identifiers. The body lives in a paragraph with
    # componentkey="comment-commentary_<uuid>"; the inner span carries
    # data-testid="expandable-text-box" and may contain an aria-hidden
    # "...more" toggle button which _clean_linkedin_text_node drops.
    "[componentkey^='comment-commentary_']",
    "[data-testid='expandable-text-box']",
)

LINKEDIN_AUTHOR_SELECTORS = (
    # Embed view
    ".comment__header a",
    ".comment__header [class*='name' i]",
    # Logged-in feed view
    ".comments-post-meta__name-text",
    ".comments-comment-meta__actor",
    ".update-components-actor__name",
    ".update-components-actor__title",
    "[class*='comments-post-meta__name' i]",
    # Generic fallback profile links
    "a[href*='/in/']",
    "a[href*='linkedin.com/in/']",
)

LINKEDIN_TIMESTAMP_SELECTORS = (
    # Embed view
    ".comment__duration-since",
    ".comment__header time",
    # Logged-in feed view
    ".comments-comment-meta__data",
    "time.comments-comment-meta__data",
    "[class*='comments-comment-meta__data' i]",
    # Generic
    "time",
    "[datetime]",
)

LINKEDIN_LIKE_SELECTORS = (
    # Embed view
    ".comment__reactions-count",
    # Logged-in feed view
    ".social-counts-reactions__count",
    ".comments-comment-social-bar__reactions-count-value",
    "[class*='comments-comment-social-bar__reactions-count' i]",
    # Generic
    "[class*='reactions-count' i]",
    "[aria-label*='reaction' i]",
    "[aria-label*='like' i]",
)

# Feed view: each post lives inside one of these container elements. We use
# them only to find the "focused" post on /feed/ pages — the single post the
# user has expanded comments on. Single-post URLs (/posts/, /feed/update/)
# typically show one container or none, so the focused-post heuristic is a
# no-op there.
LINKEDIN_FEED_POST_CONTAINER_SELECTORS = (
    "div.feed-shared-update-v2",
    "div.update-components-update-v2",
    "[data-urn*='urn:li:activity']",
    "[data-id*='urn:li:activity']",
    # Obfuscated build: ugcPost is the actual content URN under each card.
    "[data-urn*='urn:li:ugcPost']",
    "[data-id*='urn:li:ugcPost']",
)

# Markers that mean "this post has expanded comments visible right now".
# Used inside _find_linkedin_focused_post_in_feed to pick the one post the
# user clicked into.
LINKEDIN_FEED_COMMENT_INDICATOR_SELECTORS = (
    "article.comments-comment-entity",
    "div.comments-comment-entity",
    ".comments-comment-item",
    "[class*='comments-comment-entity' i]",
    "section.comment",
    # Obfuscated build: each visible reply renders with this componentkey.
    "[componentkey^='replaceableComment_']",
)

_LINKEDIN_UI_EXACT = {
    "like",
    "reply",
    "report this comment",
    "show more",
    "see more",
    "follow",
    "following",
}


def scrape_linkedin_comments(
    html: str,
    page_url: str | None = None,
    max_comments: int = 100,
) -> list[CommentItem]:
    if not html or max_comments <= 0:
        return []

    soup = BeautifulSoup(html, "html.parser")

    # Feed-view narrowing. When the captured DOM is a /feed/ page (multiple
    # post cards rendered), we restrict extraction to the single post whose
    # comments the user has expanded — the "focused" post — so we don't
    # stitch comments from unrelated cards together. Both the primary
    # parser and the smart-bundle fallback share the narrowed scope; mixing
    # scopes (primary narrow + bundle full) would let the fallback re-pollute
    # results with sibling-post text. Single-post pages (/posts/, /feed/
    # update/) return None here and keep full-document scope.
    focused_root = _find_linkedin_focused_post_in_feed(soup)
    primary_scope: BeautifulSoup | Tag = focused_root if focused_root is not None else soup
    if focused_root is not None:
        _linkedin_debug(
            "feed_focused_post",
            page_url=page_url,
            post_urn=focused_root.get("data-urn") or focused_root.get("data-id"),
        )

    roots = _collect_linkedin_comment_roots(primary_scope)
    comments: list[CommentItem] = []
    rejected_reasons: dict[str, int] = {}
    seen_keys: set[str] = set()

    for root, selector in roots:
        if len(comments) >= max_comments:
            break

        comment, reason = _build_linkedin_comment(root, selector=selector, page_url=page_url)
        if not comment:
            rejected_reasons[reason] = rejected_reasons.get(reason, 0) + 1
            continue

        key = _linkedin_dedupe_key(comment)
        if key in seen_keys:
            rejected_reasons["duplicate"] = rejected_reasons.get("duplicate", 0) + 1
            continue
        seen_keys.add(key)
        comments.append(comment)

    if len(comments) < max_comments:
        smart_bundle_scope = focused_root if focused_root is not None else soup
        for comment in _extract_linkedin_smart_bundle_comments(
            smart_bundle_scope,
            page_url=page_url,
            max_comments=max_comments - len(comments),
        ):
            key = _linkedin_dedupe_key(comment)
            if key in seen_keys:
                rejected_reasons["duplicate"] = rejected_reasons.get("duplicate", 0) + 1
                continue
            seen_keys.add(key)
            comments.append(comment)

    _linkedin_debug(
        "extraction",
        root_count=len(roots),
        parsed_count=len(comments),
        rejected_reasons=dict(sorted(rejected_reasons.items(), key=lambda item: item[1], reverse=True)[:8]),
        sample=[comment.text[:120] for comment in comments[:3]],
    )

    return apply_rank(dedupe_comments(comments)[:max_comments])


# Matches LinkedIn's three post-identity URN shapes. ugcPost / activity /
# share are interchangeable for purposes of canonical URL construction —
# Apify's LinkedIn actors and the public `feed/update/` redirect both
# accept any of them.
_LINKEDIN_POST_URN_RE = re.compile(
    r"urn:li:(?:ugcPost|activity|share):\d+",
    re.IGNORECASE,
)


def _extract_linkedin_post_urn(post_container: Tag) -> str | None:
    """Pull the canonical post URN from a feed post container.

    Order of attempts:
      1. The container's own ``data-urn`` / ``data-id`` attribute, where
         LinkedIn writes the activity / ugcPost URN on every feed card.
      2. A child comment's ``componentkey`` value, which embeds the
         parent post URN inside ``replaceableComment_urn:li:comment:(<parent>,<reply>)``.
         This fallback covers builds where the outer card no longer
         exposes the URN as an attribute but expanded comments do.

    Returns None when neither path turns up a recognisable URN — caller
    is expected to surface an empty result rather than guess.
    """
    for attr in ("data-urn", "data-id"):
        value = post_container.get(attr)
        if value:
            match = _LINKEDIN_POST_URN_RE.search(str(value))
            if match:
                return match.group(0)

    for comment in post_container.select("[componentkey^='replaceableComment_']"):
        key = str(comment.get("componentkey") or "")
        match = _LINKEDIN_POST_URN_RE.search(key)
        if match:
            return match.group(0)

    return None


def synthesize_linkedin_post_url_from_html(html: str) -> str | None:
    """Given a /feed/ raw_html capture with one focused post, return the
    canonical per-post URL Apify can target.

    Used by deep mode: the user opens the popup on /feed/ but engages with
    one specific post (expands its comments). Rather than refusing the
    deep run with "Use 'Copy link to post' first", we synthesise the URL
    the user would have copied. Returns None when no focused post is
    present so callers can fall back to the existing refusal path.

    Two-stage extraction so the heavily obfuscated build (mid-2025+ where
    post containers have hashed classes and no data-urn) still works:

      Stage 1 — `_find_linkedin_focused_post_in_feed` locates the focused
      post via known container selectors and we read its data-urn /
      data-id directly. Cheap and exact when the markup cooperates.

      Stage 2 — when stage 1 misses (no recognised container, or the
      container has no URN attribute), tally parent-post URNs across
      every comment's `componentkey` value. The focused post by definition
      has the most expanded replies in the captured DOM, so the URN that
      appears most often is the right pick. This sidesteps the
      class-name churn entirely since componentkey is the React
      renderer's stable identity.
    """
    if not html:
        return None
    soup = BeautifulSoup(html, "html.parser")

    focused = _find_linkedin_focused_post_in_feed(soup)
    if focused is not None:
        urn = _extract_linkedin_post_urn(focused)
        if urn:
            return f"https://www.linkedin.com/feed/update/{urn}/"

    urn_counts: dict[str, int] = {}
    for comment in soup.select("[componentkey^='replaceableComment_']"):
        key = str(comment.get("componentkey") or "")
        match = _LINKEDIN_POST_URN_RE.search(key)
        if match:
            urn = match.group(0)
            urn_counts[urn] = urn_counts.get(urn, 0) + 1

    if not urn_counts:
        return None

    winner = max(urn_counts.items(), key=lambda pair: pair[1])[0]
    return f"https://www.linkedin.com/feed/update/{winner}/"


def _find_linkedin_focused_post_in_feed(soup: BeautifulSoup) -> Tag | None:
    """Pick the single post whose comments the user has expanded on a feed page.

    On /feed/ the rendered DOM contains many post cards but only one (or a
    few) typically has its comment thread expanded. Returning that card's
    container lets the rest of the parser operate as if it were a single-
    post page, so we don't blend replies across unrelated subjects.

    Returns None when the document has at most one feed post container —
    a single-post detail URL, an embed view, or any non-feed shape — so the
    caller keeps full-document scope without changing behaviour for the
    pre-existing happy paths.
    """
    posts: list[Tag] = []
    seen: set[int] = set()
    for selector in LINKEDIN_FEED_POST_CONTAINER_SELECTORS:
        for node in soup.select(selector):
            if not isinstance(node, Tag):
                continue
            marker = id(node)
            if marker in seen:
                continue
            seen.add(marker)
            posts.append(node)

    if len(posts) <= 1:
        return None

    candidates: list[tuple[Tag, int]] = []
    for post in posts:
        comment_count = 0
        for selector in LINKEDIN_FEED_COMMENT_INDICATOR_SELECTORS:
            comment_count += len(post.select(selector))
        if comment_count > 0:
            candidates.append((post, comment_count))

    if not candidates:
        return None

    # Most-comments wins. In practice the user expands one post's thread, so
    # a tie is rare; when it happens, picking the deepest thread is the
    # least surprising default.
    candidates.sort(key=lambda pair: pair[1], reverse=True)
    return candidates[0][0]


def _collect_linkedin_comment_roots(soup: BeautifulSoup) -> list[tuple[Tag, str]]:
    results: list[tuple[Tag, str]] = []
    seen: set[int] = set()

    for selector in LINKEDIN_COMMENT_ROOT_SELECTORS:
        for node in soup.select(selector):
            if not isinstance(node, Tag):
                continue
            root = _promote_to_linkedin_comment_root(node)
            if not root:
                continue
            marker = id(root)
            if marker in seen:
                continue
            seen.add(marker)
            results.append((root, selector))

    return results


def _promote_to_linkedin_comment_root(node: Tag, max_depth: int = 5) -> Tag | None:
    current: Tag | None = node
    best: Tag | None = node
    best_score = _score_linkedin_comment_root(node)
    depth = 0

    while isinstance(current, Tag) and depth <= max_depth:
        score = _score_linkedin_comment_root(current)
        if score > best_score:
            best = current
            best_score = score

        context = _node_context(current)
        if re.search(r"\bsection\b.*\bcomment\b|comment-with-action", context, flags=re.IGNORECASE):
            best = current
            best_score = max(best_score, score)
            break

        parent = current.parent
        if not isinstance(parent, Tag):
            break
        if _looks_like_linkedin_comment_list(parent):
            break
        current = parent
        depth += 1

    return best if isinstance(best, Tag) and best_score >= 2.0 else None


def _score_linkedin_comment_root(node: Tag) -> float:
    context = _node_context(node)
    text_len = len(clean_text(node.get_text(" ", strip=True)))
    score = 0.0

    # Obfuscated feed build: class names are hashed, so the only durable
    # "this is a comment" signal is the React renderer's componentkey
    # attribute. `replaceableComment_<urn>` is set per-comment by LinkedIn's
    # framework — strong enough to clear the >= 2.0 acceptance bar on its
    # own, since we don't want to reject a real comment just because we
    # can't read its class names.
    componentkey = clean_text(str(node.get("componentkey") or ""))
    if componentkey.startswith("replaceableComment_") or "urn:li:comment:" in componentkey:
        score += 2.5

    if re.search(r"\bcomment\b", context, flags=re.IGNORECASE):
        score += 1.4
    # Embed view body marker
    if "comment__body" in context or node.select_one(".comment__body"):
        score += 2.0
    if node.select_one(".comment__header"):
        score += 0.8
    # Logged-in feed view body markers — same weight as embed; presence of
    # either should clear the >= 2.0 acceptance bar in
    # _promote_to_linkedin_comment_root without help from other heuristics.
    if (
        "comments-comment-item" in context
        or "comments-comment-entity" in context
        or node.select_one(".comments-comment-item__main-content, .comments-comment-item-content-body")
    ):
        score += 2.0
    if node.select_one(".comments-post-meta__name-text, .update-components-actor__name, .update-components-actor__title"):
        score += 0.8
    if node.select_one(".comment__duration-since, .comments-comment-meta__data, time, [datetime]"):
        score += 0.5
    if node.select_one(
        ".comment__actions, .comments-comment-social-bar, [class*='reactions-count' i]"
    ):
        score += 0.4
    if 16 <= text_len <= 1200:
        score += 0.7
    if text_len > 2200:
        score -= 2.5
    if _looks_like_linkedin_comment_list(node):
        score -= 4.0
    return score


def _looks_like_linkedin_comment_list(node: Tag) -> bool:
    context = _node_context(node)
    if re.search(r"comments-comments-list|comment-list|comments-list", context, flags=re.IGNORECASE):
        return True
    nested = node.select("section.comment, [class*='comment-with-action' i]")
    return len(nested) > 1


def _build_linkedin_comment(
    root: Tag,
    *,
    selector: str,
    page_url: str | None,
) -> tuple[CommentItem | None, str]:
    text = _extract_linkedin_text(root)
    if not text:
        return None, "empty_text"
    if _looks_like_linkedin_noise(text):
        return None, "noise_text"
    if not _looks_like_linkedin_comment_text(text):
        return None, "not_comment_like"

    author = _extract_linkedin_author(root)
    timestamp_raw = _extract_linkedin_timestamp(root)
    likes = _extract_linkedin_likes(root)

    return (
        CommentItem(
            text=text,
            timestamp=normalize_timestamp(timestamp_raw) if timestamp_raw else None,
            likes=likes,
            score=likes,
            user={
                "display_name": author,
                "account_age_days": None,
                "country": None,
            },
            metadata={
                "platform": "LinkedIn",
                "source": "dom",
                "selector": selector,
                "raw_timestamp": timestamp_raw,
                "source_url": page_url,
            },
        ),
        "accepted",
    )


def _extract_linkedin_text(root: Tag) -> str:
    candidates: list[str] = []
    seen: set[str] = set()

    for selector in LINKEDIN_TEXT_SELECTORS:
        for node in root.select(selector):
            if not isinstance(node, Tag):
                continue
            text = _clean_linkedin_text_node(node)
            if not text:
                continue
            lowered = text.lower()
            if lowered in seen:
                continue
            seen.add(lowered)
            candidates.append(text)

    if not candidates:
        text = _clean_linkedin_text_node(root)
        if text:
            candidates.append(text)

    if not candidates:
        return ""
    return max(candidates, key=_score_linkedin_text_candidate)


def _extract_linkedin_smart_bundle_comments(
    soup: BeautifulSoup,
    *,
    page_url: str | None,
    max_comments: int,
) -> list[CommentItem]:
    if max_comments <= 0:
        return []

    comments: list[CommentItem] = []
    rejected_reasons: dict[str, int] = {}
    try:
        smart_items = smart_detect_comments(soup, max_comments=max(max_comments * 3, 12))
    except Exception as exc:  # pragma: no cover - defensive fallback guard
        _linkedin_debug("smart_bundle_error", error=str(exc))
        return []

    for item in smart_items:
        if len(comments) >= max_comments:
            break

        parsed = _parse_linkedin_bundle_text(item.text)
        if not parsed:
            rejected_reasons["unparseable_bundle"] = rejected_reasons.get("unparseable_bundle", 0) + 1
            continue

        text = parsed["text"]
        if not _looks_like_linkedin_comment_text(text):
            rejected_reasons["not_comment_like"] = rejected_reasons.get("not_comment_like", 0) + 1
            continue

        timestamp_raw = parsed.get("timestamp")
        likes = parsed.get("likes") or 0
        comments.append(
            CommentItem(
                text=text,
                timestamp=normalize_timestamp(timestamp_raw) if timestamp_raw else None,
                likes=likes,
                score=likes,
                user={
                    "display_name": parsed.get("author"),
                    "account_age_days": None,
                    "country": None,
                },
                metadata={
                    "platform": "LinkedIn",
                    "source": "smart_bundle",
                    "selector": (item.metadata or {}).get("selector"),
                    "raw_timestamp": timestamp_raw,
                    "source_url": page_url,
                },
            )
        )

    if smart_items or comments:
        _linkedin_debug(
            "smart_bundle",
            raw_count=len(smart_items),
            parsed_count=len(comments),
            rejected_reasons=dict(sorted(rejected_reasons.items(), key=lambda entry: entry[1], reverse=True)[:8]),
            sample=[comment.text[:120] for comment in comments[:3]],
        )
    return comments


_LINKEDIN_BUNDLE_TIME_RE = re.compile(
    r"\b(?P<time>\d+\s*(?:s|m|h|d|w|mo|yr|y|sec|min|hour|day|week|month|year)s?(?:\s+ago)?|now|today|yesterday|just now)\b",
    re.IGNORECASE,
)


def _parse_linkedin_bundle_text(raw_text: str) -> dict[str, Any] | None:
    text = clean_text(raw_text)
    if not text or _looks_like_linkedin_noise(text):
        return None

    match = None
    for candidate in _LINKEDIN_BUNDLE_TIME_RE.finditer(text):
        tail = text[candidate.end():]
        if re.match(r"\s*(?:Edited\s+)?(?:Follow(?:ing)?\s+)?(?:Report this comment\s+)?", tail, flags=re.IGNORECASE):
            match = candidate

    if not match:
        return None

    prefix = clean_text(text[: match.start()])
    tail = clean_text(text[match.end():])
    tail = re.sub(r"^(?:Edited\s+)?(?:Follow(?:ing)?\s+)?", "", tail, flags=re.IGNORECASE).strip()
    tail = re.sub(r"^Report this comment\s+", "", tail, flags=re.IGNORECASE).strip()
    body = _strip_linkedin_action_tail(tail)
    if not body:
        return None

    return {
        "author": _extract_author_from_bundle_prefix(prefix),
        "timestamp": clean_text(match.group("time")),
        "likes": _extract_likes_from_bundle_tail(tail),
        "text": body,
    }


def _strip_linkedin_action_tail(text: str) -> str:
    cleaned = clean_text(text)
    if not cleaned:
        return ""

    cleaned = re.sub(
        r"\s+(?:Like|Reply|Report this comment|See translation|Show translation|Show more)\b.*$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\s+\d+(?:\.\d+)?[KMB]?\s+Reactions?\b.*$", "", cleaned, flags=re.IGNORECASE)
    return clean_text(cleaned)


def _extract_author_from_bundle_prefix(prefix: str) -> str | None:
    cleaned = clean_text(prefix)
    if not cleaned:
        return None

    if "," in cleaned:
        cleaned = cleaned.split(",", 1)[0]
    degree_split = re.split(r"\b(?:1st|2nd|3rd\+?)\b", cleaned, maxsplit=1, flags=re.IGNORECASE)
    if degree_split:
        cleaned = degree_split[0]
    cleaned = re.sub(r"\s+(?:Verified Profile|Open to work|Premium Profile)\b.*$", "", cleaned, flags=re.IGNORECASE)
    return _clean_linkedin_author(cleaned)


def _extract_likes_from_bundle_tail(text: str) -> int:
    match = re.search(r"\b(\d+(?:\.\d+)?[KMB]?)\s+Reactions?\b", text, flags=re.IGNORECASE)
    if not match:
        return 0
    return parse_compact_number(match.group(1)) or 0


def _clean_linkedin_text_node(node: Tag) -> str:
    fragment = BeautifulSoup(str(node), "html.parser")
    for noisy in fragment.select(
        "script, style, svg, img, picture, video, source, button, input, textarea, select, "
        # Embed view chrome
        ".comment__header, .comment__actions, [class*='comment__actions' i], "
        "[class*='duration-since' i], [class*='reactions-count' i], "
        # Logged-in feed view chrome — actor row, meta strip, social bar all
        # repeat author/timestamp/like info already extracted via dedicated
        # selectors. Leaving them in pollutes the comment body with strings
        # like "Owen Obozokhae 2h Like Reply".
        ".comments-comment-meta, [class*='comments-comment-meta' i], "
        ".comments-post-meta, [class*='comments-post-meta' i], "
        ".comments-comment-social-bar, [class*='comments-comment-social-bar' i], "
        ".update-components-actor, [class*='update-components-actor' i], "
        # Generic
        "[aria-hidden='true'], [role='button']"
    ):
        noisy.decompose()

    text = clean_text(fragment.get_text(" ", strip=True))
    text = re.sub(r"^\s*Report this comment\s+", "", text, flags=re.IGNORECASE)
    # LinkedIn UI uses capitalised "Like" / "Reply" / "Report this comment" as
    # button labels. Prose uses lowercase ("please reply", "I really like").
    # Dropping the IGNORECASE flag keeps the strip targeted at UI button text
    # only and prevents truncating a comment that ends with a lowercase
    # "reply" / "like".
    text = re.sub(r"\s+(?:Like|Reply|Report this comment)(?:\s+\d+\s+Reactions?)?\s*$", "", text)
    return clean_text(text)


def _score_linkedin_text_candidate(text: str) -> tuple[int, int, int]:
    cleaned = clean_text(text)
    has_sentence_punctuation = 1 if re.search(r"[.!?\u3002\uff01\uff1f]", cleaned) else 0
    likely_sentence = 1 if len(cleaned.split()) >= 3 or has_sentence_punctuation else 0
    return (likely_sentence, has_sentence_punctuation, len(cleaned))


def _extract_linkedin_author(root: Tag) -> str | None:
    header = root.select_one(".comment__header")
    scope = header if isinstance(header, Tag) else root

    for selector in LINKEDIN_AUTHOR_SELECTORS:
        for node in scope.select(selector):
            if not isinstance(node, Tag):
                continue
            # Obfuscated feed view duplicates the name across two spans
            # inside a profile link: a sr-only descriptor span (no
            # aria-hidden) carrying the *full* accessible string
            # ("Michael Plis Executive Top Voice Profile 3rd+") and a
            # visible-only span with aria-hidden="true" carrying the
            # rendered name ("Michael Plis"). Reading both with get_text
            # concatenates them into a noise blob that fails the length
            # guard. Prefer the aria-hidden visible span when available.
            visible_node = node.select_one("[aria-hidden='true']")
            visible_text = (
                visible_node.get_text(" ", strip=True)
                if isinstance(visible_node, Tag)
                else ""
            )
            text = clean_text(
                node.get("title")
                or node.get("aria-label")
                or visible_text
                or node.get_text(" ", strip=True)
            )
            author = _clean_linkedin_author(text)
            if author:
                return author
    return None


def _clean_linkedin_author(text: str) -> str | None:
    cleaned = clean_text(text)
    if not cleaned:
        return None
    # Strip everything from the connection-degree marker onward \u2014 the
    # screen-reader text appends "1st" / "2nd" / "3rd+" after the name.
    cleaned = re.split(
        r"\s+(?:1st|2nd|3rd\+?|3rd|4th)\b",
        cleaned,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    # Bullet / pipe separators between name and pronouns or title.
    cleaned = re.split(r"\s+[\u2022|]\s+", cleaned, maxsplit=1)[0]
    # Status / category badges injected by the sr-only span. Order matters:
    # "Top Voice Profile" must match before plain "Profile" tail-strip.
    cleaned = re.sub(
        r"\s+(?:Executive\s+)?(?:Top\s+Voice|Influencer|Verified\s+Profile|"
        r"Open\s+to\s+work|Premium\s+Profile|Hiring|Creator\s+badge)\b.*$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    # Profile suffix that sometimes lingers after badge stripping.
    cleaned = re.sub(r"\s+Profile\s*$", "", cleaned, flags=re.IGNORECASE)
    # Bullet / pipe left over when the degree marker was stripped before the
    # trailing whitespace could anchor the earlier split (e.g. "Name  • 3rd+"
    # becomes "Name  •" after the degree strip — the bullet rule wants
    # whitespace on both sides, so it has to be removed here).
    cleaned = re.sub(r"\s*[•|]\s*$", "", cleaned)
    cleaned = clean_text(cleaned.strip(" ,-"))
    lowered = cleaned.lower()
    if lowered in _LINKEDIN_UI_EXACT:
        return None
    if len(cleaned) > 80 or len(cleaned.split()) > 8:
        return None
    return cleaned or None


def _extract_linkedin_timestamp(root: Tag) -> str | None:
    for selector in LINKEDIN_TIMESTAMP_SELECTORS:
        for node in root.select(selector):
            if not isinstance(node, Tag):
                continue
            text = clean_text(node.get("datetime") or node.get("title") or node.get_text(" ", strip=True))
            if text and _looks_like_linkedin_timestamp(text):
                return text
    # Obfuscated feed view has no <time>, no [datetime], no
    # comment__duration-since class — the relative time renders as a bare
    # "1w" / "3d" inside a <p> with hashed classes. Scan short paragraphs
    # for anything that matches the linkedin-timestamp shape and take the
    # first hit. Constrained to <p> to avoid matching "1w" embedded in
    # body text.
    for p in root.find_all("p"):
        text = clean_text(p.get_text(" ", strip=True))
        if text and len(text) <= 12 and _looks_like_linkedin_timestamp(text):
            return text
    return None


def _looks_like_linkedin_timestamp(text: str) -> bool:
    cleaned = clean_text(text).lower()
    if not cleaned or len(cleaned) > 40:
        return False
    return bool(
        re.fullmatch(r"\d+\s*(?:s|m|h|d|w|mo|yr|y|sec|min|hour|day|week|month|year)s?(?:\s+ago)?", cleaned)
        or re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}.*", cleaned)
        or cleaned in {"now", "today", "yesterday", "just now"}
    )


def _extract_linkedin_likes(root: Tag) -> int:
    best = 0
    for selector in LINKEDIN_LIKE_SELECTORS:
        for node in root.select(selector):
            if not isinstance(node, Tag):
                continue
            values = [
                clean_text(node.get("aria-label")),
                clean_text(node.get("title")),
                clean_text(node.get_text(" ", strip=True)),
            ]
            for value in values:
                parsed = _parse_linkedin_like_value(value)
                if parsed is not None:
                    best = max(best, parsed)

    # Obfuscated feed view: the count is buried in a sr-only span with a
    # hashed class but readable text "<N> reactions". The visible badge
    # often shows just "<N>" with no anchor. Walk descendant text for the
    # accessible phrasing as a fallback.
    if best == 0:
        for node in root.find_all(string=True):
            value = clean_text(str(node))
            if not value:
                continue
            match = re.search(
                r"\b(\d+(?:\.\d+)?[KMB]?)\s+reactions?\b",
                value,
                flags=re.IGNORECASE,
            )
            if match:
                parsed = parse_compact_number(match.group(1))
                if parsed is not None:
                    best = max(best, parsed)
    return best


def _parse_linkedin_like_value(value: str | None) -> int | None:
    text = clean_text(value or "")
    if not text:
        return None
    lowered = text.lower()
    if "comment" in lowered and not re.search(r"reaction|like", lowered):
        return None
    parsed = parse_compact_number(text)
    return parsed if parsed is not None else None


def _looks_like_linkedin_comment_text(text: str) -> bool:
    cleaned = clean_text(text)
    if not cleaned:
        return False
    if _looks_like_linkedin_noise(cleaned):
        return False
    if looks_like_comment(cleaned):
        return True
    return len(cleaned) >= 3 and cleaned.lower() not in _LINKEDIN_UI_EXACT


def _looks_like_linkedin_noise(text: str) -> bool:
    lowered = clean_text(text).lower()
    if not lowered:
        return True
    if lowered in _LINKEDIN_UI_EXACT:
        return True
    if re.fullmatch(r"\d+\s*(?:reactions?|comments?|replies)", lowered):
        return True
    if any(marker in lowered for marker in ("help center", "ad choices", "get the linkedin app")):
        return True
    return False


def _linkedin_dedupe_key(comment: CommentItem) -> str:
    author = clean_text((comment.user or {}).get("display_name") or "").lower()
    timestamp = clean_text(comment.timestamp or "").lower()
    text = clean_text(comment.text).lower()
    return "|".join(part for part in (author, timestamp, text) if part)


def _node_context(node: Tag) -> str:
    classes = " ".join(node.get("class", [])[:8]) if isinstance(node.get("class"), list) else clean_text(str(node.get("class") or ""))
    node_id = clean_text(str(node.get("id") or ""))
    role = clean_text(str(node.get("role") or ""))
    return clean_text(f"{node.name or ''} {classes} {node_id} {role}").lower()
