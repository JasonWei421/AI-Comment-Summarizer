"""
TikTok-specific normal/basic scraping helpers.

This parser is designed for DOM HTML captured from the TikTok web page by the
browser extension. It intentionally does not use TikTok private APIs.

Basic goals:
1. Extract already-visible comments from the current DOM.
2. Avoid treating the main video caption, recommended videos, buttons, or stats
   as comments.
3. Keep only leaf-level comment cards, so a parent thread is not merged with its
   replies.
4. Parse like counts conservatively from explicit like/digg nodes only.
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
    looks_like_noise_text,
    normalize_timestamp,
    parse_compact_number,
)

logger = logging.getLogger(__name__)


def _tiktok_debug(stage: str, **fields: Any) -> None:
    logger.info("[SCRAPER DEBUG][tiktok_%s] %s", stage, fields)


TIKTOK_COMMENT_CONTAINER_SELECTORS = (
    # Current TikTok web DOM usually renders each visible comment under this wrapper.
    # This is the selector that appeared in the failing log from smart_detect.
    "[class*='DivCommentObjectWrapper']",
    "[class*='CommentObjectWrapper']",
    "[data-e2e='comment-item']",
    "[data-e2e='search-comment-item']",
    "[class*='DivCommentItemContainer']",
    "[class*='CommentItemContainer']",
    "li[class*='comment-item' i]",
    "div[class*='comment-item' i]",
)

# Inner nodes are useful as anchors when TikTok changes the outer wrapper name.
# They are promoted upward to a card before extraction; they are not treated as
# independent comment cards directly.
TIKTOK_COMMENT_ANCHOR_SELECTORS = (
    "[data-e2e*='comment-level' i]",
    "[data-e2e='comment-text']",
    "[data-e2e*='comment-username' i]",
    "[data-e2e*='comment-time' i]",
    "[class*='DivCommentContentContainer']",
    "[class*='CommentContentContainer']",
    "[class*='DivCommentTextContainer']",
    "[class*='CommentTextContainer']",
    "[class*='PCommentText']",
    "[class*='SpanCommentText']",
)

TIKTOK_COMMENT_LIST_ROOT_SELECTORS = (
    "[data-e2e='comment-list']",
    "[data-e2e*='comment-list' i]",
    "[class*='DivCommentListContainer']",
    "[class*='CommentListContainer']",
    "[class*='DivCommentList']",
    "[class*='CommentList']",
    "[class*='DivCommentPanel']",
    "[class*='CommentPanel']",
    "[class*='DivCommentContainer']",
)

TIKTOK_TEXT_SELECTORS = (
    "[data-e2e='comment-level-1']",
    "[data-e2e='comment-level-2']",
    "[data-e2e*='comment-level' i]",
    "[data-e2e='comment-text']",
    "p[data-e2e='comment-text']",
    "span[data-e2e='comment-text']",
    "[class*='PCommentText']",
    "[class*='SpanCommentText']",
    "[class*='CommentText']",
    "[class*='DivCommentTextContainer']",
    "[class*='CommentTextContainer']",
    "p[class*='comment-text' i]",
    "span[class*='comment-text' i]",
)

TIKTOK_AUTHOR_SELECTORS = (
    "[data-e2e='comment-username-1']",
    "[data-e2e='comment-username-2']",
    "[data-e2e='comment-username']",
    "[data-e2e*='comment-username' i]",
    "a[href^='/@']",
    "a[href*='tiktok.com/@']",
    "[class*='StyledUserLinkName']",
    "[class*='CommentAuthorName']",
    "[class*='UserName']",
    "[class*='AuthorName']",
)

TIKTOK_TIME_SELECTORS = (
    "time",
    "[datetime]",
    "[data-e2e='comment-time-1']",
    "[data-e2e='comment-time-2']",
    "[data-e2e='comment-time']",
    "[data-e2e*='comment-time' i]",
    "[class*='SpanCreatedTime']",
    "[class*='CreatedTime']",
    "[class*='CommentTime']",
    "[class*='Time']",
)

TIKTOK_LIKE_SELECTORS = (
    "[data-e2e='comment-like-count']",
    "[data-e2e='comment-like-icon']",
    "[data-e2e*='comment-like' i]",
    "[aria-label*='like' i]",
    "[aria-label*='likes' i]",
    "[title*='like' i]",
    "button[class*='Like' i]",
    "[class*='DivLikeWrapper']",
    "[class*='LikeWrapper']",
    "span[class*='LikeCount']",
    "strong[class*='Count']",
    "span[class*='Count']",
    "[class*='like-count' i]",
)

_TIKTOK_VIDEO_ID_RE = re.compile(r"/video/(\d+)")
_TIKTOK_HANDLE_RE = re.compile(r"/@([A-Za-z0-9._-]{2,})")
_TIKTOK_TIMESTAMP_RE = re.compile(
    r"^(?:"
    r"\d{1,2}[-/.]\d{1,2}(?:[-/.]\d{2,4})?|"
    r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|"
    r"\d+\s*(?:s|sec|m|min|h|hr|d|day|w|wk|mo|month|y|yr)s?\s*(?:ago)?|"
    r"just now|today|yesterday"
    r")$",
    re.IGNORECASE,
)

_TIKTOK_UI_TOKEN_RE = re.compile(
    r"^(?:"
    r"reply|replies|view replies|view more replies|hide replies|"
    r"like|likes|share|copy link|report|translate|see translation|"
    r"follow|following|friends|creator|pinned|"
    r"original sound|view more|show more"
    r")$",
    re.IGNORECASE,
)

_TIKTOK_NOISE_CONTAINS_RE = re.compile(
    r"(?:"
    r"cookie policy|privacy policy|terms of service|log in to follow creators|"
    r"download tiktok|open tiktok|get app|keyboard shortcuts|"
    r"for you|following|friends tab|recommended|sponsored|promoted"
    r")",
    re.IGNORECASE,
)

# TikTok truncates long comments in the visible DOM and exposes the rest only
# after the user clicks the inline expander. The trailing label survives
# extraction in some DOM variants (case where the link is a <span>), and the
# expander DOM marker is the authoritative signal in the variant where the
# anchor button is decomposed by _extract_clean_tiktok_text.
#
# Important: the expander phrase MUST be preceded by a truncation marker
# (Unicode ellipsis `…` or `..`+). TikTok's button is always rendered
# right after a `...` truncation indicator, so requiring the marker here
# is what tells real button leakage ("lorem ipsum...See more") apart
# from natural prose ending in the same words ("I want to read more").
# Without this anchor the regex truncated genuine sentences containing a
# trailing "read more" / "see more" phrase — the same class of bug
# documented in bilibili_normal.py for "点赞" / "分享".
_TIKTOK_TRAILING_EXPANDER_RE = re.compile(
    # `…+` allows the Chinese double-ellipsis "……" some platforms emit
    # alongside the expander; `\.{2,}` covers the ASCII "..." form.
    r"(?:[…]+|\.{2,})"
    r"\s*"
    r"(?:read\s*more|show\s*more|see\s*more|expand|更多|展开|查看更多)"
    r"\s*[\".!?,]*\s*$",
    re.IGNORECASE,
)
_TIKTOK_EXPANDER_NODE_SELECTOR = (
    "[data-e2e*='show-more' i], "
    "[data-e2e*='comment-show-more' i], "
    "[data-e2e*='comment_show_more' i], "
    "[data-e2e*='see-more' i], "
    "[class*='SeeMore' i], "
    "[class*='ShowMore' i], "
    "[class*='ReadMore' i], "
    "[class*='MoreLink' i], "
    "[class*='ExpandText' i]"
)
_TIKTOK_EXPANDER_LITERAL_LABELS = {
    "see more",
    "read more",
    "show more",
    "more",
    "...more",
    "更多",
    "展开",
    "查看更多",
}



def scrape_tiktok_comments(
    html: str,
    page_url: str | None = None,
    max_comments: int = 100,
) -> list[CommentItem]:
    """Extract visible TikTok comments from a browser-captured DOM."""
    if not html or max_comments <= 0:
        return []

    soup = BeautifulSoup(html, "html.parser")
    comments: list[CommentItem] = []
    seen_keys: set[str] = set()

    roots = _find_tiktok_comment_roots(soup, target_count=max_comments)
    candidate_count = 0
    rejected_reasons: dict[str, int] = {}
    ambiguous_short_timestamp_count = 0

    main_video_id = _extract_video_id(page_url or "")

    for element, selector in roots:
        candidate_count += 1
        if len(comments) >= max_comments:
            break

        comment, reason = _build_tiktok_comment(
            element,
            selector=selector,
            page_url=page_url,
            main_video_id=main_video_id,
        )
        if not comment:
            rejected_reasons[reason] = rejected_reasons.get(reason, 0) + 1
            continue

        dedupe_key = _tiktok_dedupe_key(comment)
        if dedupe_key in seen_keys:
            rejected_reasons["duplicate"] = rejected_reasons.get("duplicate", 0) + 1
            continue
        seen_keys.add(dedupe_key)

        raw_timestamp = clean_text((getattr(comment, "metadata", None) or {}).get("raw_timestamp") or "")
        if raw_timestamp and _is_tiktok_ambiguous_short_date(raw_timestamp) and not getattr(comment, "timestamp", None):
            ambiguous_short_timestamp_count += 1

        comments.append(comment)

    truncated_comments = [
        c for c in comments
        if (c.metadata or {}).get("truncated_by_platform") is True
    ]

    _tiktok_debug(
        "extraction",
        candidate_count=candidate_count,
        parsed_count=len(comments),
        ambiguous_short_timestamp_count=ambiguous_short_timestamp_count,
        truncated_by_platform_count=len(truncated_comments),
        truncated_sample=[clean_text(c.text)[:120] for c in truncated_comments[:5]],
        rejected_reasons=dict(sorted(rejected_reasons.items(), key=lambda item: item[1], reverse=True)[:8]),
        sample=[clean_text(comment.text)[:120] for comment in comments[:3]],
    )

    return apply_rank(dedupe_comments(comments)[:max_comments])


# Backward-compatible alias if the caller names platform functions as
# scrape_<platform>_comments.
def scrape_tiktok_dom_comments(
    html: str,
    page_url: str | None = None,
    max_comments: int = 100,
) -> list[CommentItem]:
    return scrape_tiktok_comments(html=html, page_url=page_url, max_comments=max_comments)



def _find_tiktok_comment_roots(
    soup: BeautifulSoup,
    target_count: int | None = None,
) -> list[tuple[Tag, str]]:
    """
    Locate TikTok comment cards with a fast path first.

    The expensive part of the old implementation was that even after the DOM
    already exposed many stable DivCommentObjectWrapper cards, it still scanned
    every inner anchor selector such as comment-level / comment-username / time.
    On TikTok pages this can multiply selector work and produce many duplicate
    promoted candidates.
    """
    results: list[tuple[Tag, str]] = []
    seen: set[int] = set()
    selector_hits: dict[str, int] = {}
    phase_counts: dict[str, int] = {}

    # For Basic Analysis, once stable card wrappers have provided enough visible
    # comments, avoid anchor fallback. This keeps preflight and normal scraping
    # fast while still allowing fallback when the stable wrapper is absent.
    early_stop_target = max(1, min(int(target_count or 50), 50))

    def add(node: Tag, selector: str, *, phase: str) -> None:
        if not isinstance(node, Tag):
            return
        promoted = _promote_to_tiktok_comment_card(node)
        if not promoted:
            return
        if not _looks_like_single_tiktok_comment(promoted):
            return
        marker = id(promoted)
        if marker in seen:
            return
        seen.add(marker)
        results.append((promoted, selector))
        phase_counts[phase] = phase_counts.get(phase, 0) + 1

    def scan_selector(base: Tag | BeautifulSoup, selector: str, *, selector_key: str, phase: str) -> None:
        elements = [element for element in base.select(selector) if isinstance(element, Tag)]
        if elements:
            selector_hits[selector_key] = selector_hits.get(selector_key, 0) + len(elements)
        for element in elements:
            add(element, selector, phase=phase)

    def emit_debug(*, early_stop_reason: str | None = None) -> None:
        _tiktok_debug(
            "root_scan",
            early_stop_reason=early_stop_reason,
            early_stop_target=early_stop_target,
            selector_hits=dict(sorted(selector_hits.items(), key=lambda item: item[1], reverse=True)[:12]),
            phase_counts=dict(sorted(phase_counts.items(), key=lambda item: item[1], reverse=True)),
            root_count=len(results),
            sample_signatures=[_node_signature(node) for node, _selector in results[:5]],
        )

    # 1) Fast path: TikTok's current visible comment card wrapper. If this is
    # enough, do not scan anchor selectors at all.
    for selector in (
        "[class*='DivCommentObjectWrapper']",
        "[class*='CommentObjectWrapper']",
        "[data-e2e='comment-item']",
        "[data-e2e='search-comment-item']",
    ):
        scan_selector(soup, selector, selector_key=f"fast:{selector}", phase="fast_wrapper")
        if len(results) >= early_stop_target:
            emit_debug(early_stop_reason="fast_wrapper_enough")
            return results

    # 2) Prefer known comment-list roots and direct card containers. Still avoid
    # anchor scans until direct containers have failed to find enough cards.
    root_nodes: list[tuple[Tag, str]] = []
    for root_selector in TIKTOK_COMMENT_LIST_ROOT_SELECTORS:
        roots = [root for root in soup.select(root_selector) if isinstance(root, Tag)]
        if roots:
            selector_hits[f"root:{root_selector}"] = selector_hits.get(f"root:{root_selector}", 0) + len(roots)
        root_nodes.extend((root, root_selector) for root in roots)

    for root, root_selector in root_nodes:
        for selector in TIKTOK_COMMENT_CONTAINER_SELECTORS:
            scan_selector(
                root,
                selector,
                selector_key=f"{root_selector} -> {selector}",
                phase="root_container",
            )
        if len(results) >= early_stop_target:
            emit_debug(early_stop_reason="root_container_enough")
            return results

    # 3) Global container fallback when comment-list roots are absent or sparse.
    for selector in TIKTOK_COMMENT_CONTAINER_SELECTORS:
        scan_selector(soup, selector, selector_key=f"global:{selector}", phase="global_container")
        if len(results) >= early_stop_target:
            emit_debug(early_stop_reason="global_container_enough")
            return results

    # 4) Last resort only: anchor on inner text/author/time nodes and promote
    # upward. This is intentionally skipped when direct wrappers already worked.
    for root, root_selector in root_nodes:
        for selector in TIKTOK_COMMENT_ANCHOR_SELECTORS:
            elements = [element for element in root.select(selector) if isinstance(element, Tag)]
            if elements:
                key = f"{root_selector} -> anchor:{selector}"
                selector_hits[key] = selector_hits.get(key, 0) + len(elements)
            for element in elements:
                add(element, f"anchor:{selector}", phase="root_anchor")
        if len(results) >= early_stop_target:
            emit_debug(early_stop_reason="root_anchor_enough")
            return results

    for selector in TIKTOK_COMMENT_ANCHOR_SELECTORS:
        elements = [element for element in soup.select(selector) if isinstance(element, Tag)]
        if elements:
            key = f"global_anchor:{selector}"
            selector_hits[key] = selector_hits.get(key, 0) + len(elements)
        for element in elements:
            add(element, f"anchor:{selector}", phase="global_anchor")
        if len(results) >= early_stop_target:
            emit_debug(early_stop_reason="global_anchor_enough")
            return results

    emit_debug(early_stop_reason=None)
    return results

def _promote_to_tiktok_comment_card(node: Tag, max_depth: int = 7) -> Tag | None:
    current: Tag | None = node
    best: Tag | None = node
    score = _score_tiktok_comment_card(node)
    best_score = score
    depth = 0

    while isinstance(current, Tag) and depth <= max_depth:
        if score > best_score:
            best = current
            best_score = score

        # Current TikTok DOM frequently has DivCommentObjectWrapper as the
        # stable leaf card. Stop there even if ancestors also contain the word
        # "comment", because promoting higher merges sibling comments/replies.
        current_context = f"{_node_signature(current)} {_attr_blob(current)}".lower()
        if re.search(r"divcommentobjectwrapper|commentobjectwrapper|commentitemcontainer|data-e2e=comment-item", current_context):
            best = current
            best_score = max(best_score, score)
            break

        parent = current.parent
        if not isinstance(parent, Tag):
            break
        if _looks_like_tiktok_thread_or_list(parent):
            break

        parent_score = _score_tiktok_comment_card(parent)
        parent_text_len = len(clean_text(parent.get_text(" ", strip=True)))
        current_text_len = len(clean_text(current.get_text(" ", strip=True)))

        # Do not promote into a large wrapper that likely contains multiple
        # replies or action blocks.
        if parent_text_len > max(current_text_len + 360, 980):
            break
        if parent_score < score - 1.0:
            break

        current = parent
        score = parent_score
        depth += 1

    return best if isinstance(best, Tag) and best_score >= 1.6 else None


def _score_tiktok_comment_card(node: Tag) -> float:
    signature = _node_signature(node)
    attrs = _attr_blob(node)
    context = f"{signature} {attrs}"
    text = clean_text(node.get_text(" ", strip=True))
    score = 0.0

    if re.search(r"comment", context, re.IGNORECASE):
        score += 2.0
    if "data-e2e='comment-item'" in context or 'data-e2e="comment-item"' in context:
        score += 2.0
    if _select_first_text(node, TIKTOK_TEXT_SELECTORS):
        score += 1.8
    if _extract_tiktok_author(node):
        score += 1.0
    if _has_tiktok_timestamp_marker(node):
        score += 0.8
    if _has_tiktok_like_marker(node):
        score += 0.5

    text_len = len(text)
    if 4 <= text_len <= 600:
        score += 0.8
    elif text_len > 1200:
        score -= 2.5

    if _looks_like_tiktok_thread_or_list(node):
        score -= 4.0
    if _looks_like_non_comment_tiktok_region(node):
        score -= 4.0

    return score


def _has_tiktok_timestamp_marker(element: Tag) -> bool:
    """Cheap yes/no check used during scoring/promotion.

    Avoids the span/div fallback scan in _extract_tiktok_timestamp because
    scoring only needs to know whether a timestamp node exists, not its value.
    """
    for selector in TIKTOK_TIME_SELECTORS:
        node = element.select_one(selector)
        if not isinstance(node, Tag):
            continue
        text = clean_text(
            node.get("datetime")
            or node.get("title")
            or node.get("aria-label")
            or node.get_text(" ", strip=True)
        )
        if text and _looks_like_tiktok_time_text(text):
            return True
    return False



def _looks_like_single_tiktok_comment(element: Tag) -> bool:
    if _looks_like_non_comment_tiktok_region(element):
        return False
    if _looks_like_tiktok_thread_or_list(element):
        return False

    text = _extract_tiktok_text(element)
    if not text:
        return False

    signal_count = 0
    if _select_first_text(element, TIKTOK_TEXT_SELECTORS):
        signal_count += 1
    if _extract_tiktok_author(element):
        signal_count += 1
    if _has_tiktok_timestamp_marker(element):
        signal_count += 1
    if _has_tiktok_like_marker(element):
        signal_count += 1
    if re.search(r"comment", _node_signature(element), re.IGNORECASE):
        signal_count += 1

    # TikTok often exposes comment text + time/like in hashed classes while
    # author nodes may be absent from copied DOM. A validated text candidate
    # plus one structural comment hint is enough.
    if signal_count >= 2:
        return True
    context = f"{_node_signature(element)} {_attr_blob(element)}"
    return signal_count >= 1 and re.search(r"commentobjectwrapper|commentitem|comment", context, re.IGNORECASE) is not None



def _looks_like_tiktok_thread_or_list(element: Tag) -> bool:
    signature = _node_signature(element)
    attrs = _attr_blob(element)
    context = f"{signature} {attrs}"

    if re.search(r"comment-list|commentlist|reply-list|replylist", context, re.IGNORECASE):
        return True

    nested_comment_count = 0
    for selector in TIKTOK_COMMENT_CONTAINER_SELECTORS:
        nested_comment_count += len(element.select(selector))
        if nested_comment_count > 1:
            return True

    text = clean_text(element.get_text(" ", strip=True))
    if len(text) > 1400 and re.search(r"view replies|hide replies|reply", text, re.IGNORECASE):
        return True

    return False



def _looks_like_non_comment_tiktok_region(element: Tag) -> bool:
    signature = _node_signature(element)
    attrs = _attr_blob(element)
    context = f"{signature} {attrs}"

    if re.search(
        r"caption|desc|video-card|recommend|share|sidebar|header|footer|nav|modal|dialog|login|search|music|sound|creator|profile-card",
        context,
        re.IGNORECASE,
    ):
        if not re.search(r"comment", context, re.IGNORECASE):
            return True

    role = clean_text(str(element.get("role") or "")).lower()
    if role in {"dialog", "navigation", "menu", "button"}:
        return True

    return False



def _build_tiktok_comment(
    element: Tag,
    *,
    selector: str,
    page_url: str | None,
    main_video_id: str | None,
) -> tuple[CommentItem | None, str]:
    author = _extract_tiktok_author(element)
    author_handle = _extract_tiktok_handle(element)
    timestamp_text = _extract_tiktok_timestamp(element)
    text = _extract_tiktok_text(element, author=author, timestamp_text=timestamp_text)
    if not text:
        return None, "empty_text"
    if _looks_like_tiktok_noise(text):
        return None, "noise_text"
    if looks_like_noise_text(text):
        return None, "generic_noise_text"
    if not _looks_like_tiktok_comment_text(text):
        return None, "not_comment_like"

    # TikTok hides the tail of long comments behind a "See more" expander; the
    # rest of the body is loaded only after the user clicks. Detect both the
    # DOM-level marker (case where the link is decomposed by
    # _extract_clean_tiktok_text) and the trailing literal label (case where
    # the marker survives extraction), so the frontend can show a hint.
    has_expander_node = _has_tiktok_expander_marker(element)
    text, stripped_trailing_expander = _strip_trailing_tiktok_expander_text(text)
    truncated_by_platform = has_expander_node or stripped_trailing_expander
    if not text:
        return None, "expander_only"

    likes = _extract_tiktok_likes(element)
    source_comment_id = _extract_tiktok_comment_id(element)

    # TikTok comment cards should not normally expose the current video id as
    # their own id. If this happens, it is usually the main video/caption card.
    if main_video_id and source_comment_id == main_video_id:
        return None, "main_video_card"

    is_reply = _is_tiktok_reply(element)

    return (
        CommentItem(
            source_comment_id=source_comment_id,
            text=text,
            timestamp=_normalize_tiktok_timestamp(timestamp_text),
            likes=likes,
            score=likes,
            is_reply=is_reply,
            reply_depth=1 if is_reply else 0,
            user={
                "display_name": author,
                "account_age_days": None,
                "country": None,
            },
            metadata={
                "platform": "TikTok",
                "source": "dom",
                "selector": selector,
                "author_handle": author_handle,
                "raw_timestamp": timestamp_text,
                "source_url": page_url,
                "truncated_by_platform": truncated_by_platform,
            },
        ),
        "accepted",
    )


def _has_tiktok_expander_marker(element: Tag) -> bool:
    """Detect a TikTok 'See more' / 'Show more' expander inside this comment.

    Two signals are checked:
    1. A descendant matching common TikTok expander class/data-e2e patterns.
    2. A descendant whose visible text exactly equals one of the literal
       expander labels (case-insensitive), which catches DOM variants where
       the class name is hashed beyond recognition.
    """
    if element.select_one(_TIKTOK_EXPANDER_NODE_SELECTOR):
        return True

    for node in element.select("a, span, button, div"):
        if not isinstance(node, Tag):
            continue
        label = clean_text(node.get_text(" ", strip=True)).lower()
        if label in _TIKTOK_EXPANDER_LITERAL_LABELS:
            return True
    return False


def _strip_trailing_tiktok_expander_text(text: str) -> tuple[str, bool]:
    """Strip the inline 'See more' suffix when it survived text extraction.

    Returns the cleaned text and a boolean indicating whether the suffix was
    present. Keeps the rest of the body untouched so the frontend does not
    have to do its own stripping when this signal already fired in backend.
    """
    if not text:
        return text, False
    match = _TIKTOK_TRAILING_EXPANDER_RE.search(text)
    if not match:
        return text, False
    stripped = text[:match.start()].rstrip(" ,.;:|\"'“”‘’\t\n")
    return stripped, True



def _is_tiktok_ambiguous_short_date(text: str | None) -> bool:
    """Return True for TikTok short month-day strings such as 1-30 or 4/12.

    These are useful as raw display timestamps but unsafe as normalized dates
    without knowing the year and locale, so they should stay in metadata only.
    """
    cleaned = clean_text(text or "").lower()
    return bool(re.fullmatch(r"\d{1,2}[-/.]\d{1,2}", cleaned))


def _normalize_tiktok_timestamp(timestamp_text: str | None) -> str | None:
    if not timestamp_text:
        return None
    if _is_tiktok_ambiguous_short_date(timestamp_text):
        return None
    return normalize_timestamp(timestamp_text)


def _extract_tiktok_text(
    element: Tag,
    *,
    author: str | None = None,
    timestamp_text: str | None = None,
) -> str:
    candidates: list[str] = []
    seen: set[str] = set()
    author = author or _extract_tiktok_author(element)
    timestamp_text = timestamp_text or _extract_tiktok_timestamp(element)

    def add_candidate(raw: str, source: str) -> None:
        text = _clean_tiktok_comment_body_candidate(raw, author=author, timestamp_text=timestamp_text)
        if not text:
            return
        lowered = text.lower()
        if lowered in seen:
            return
        seen.add(lowered)
        if _looks_like_tiktok_noise(text):
            return
        candidates.append(text)

    for selector in TIKTOK_TEXT_SELECTORS:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            add_candidate(_extract_clean_tiktok_text(node), selector)

    if not candidates:
        # Conservative fallback: clone the element and remove metadata/actions,
        # then look for the best short text fragment.
        for text in _extract_leaf_text_candidates(element):
            add_candidate(text, "leaf")

    if not candidates:
        # TikTok may render the whole comment as one wrapper text:
        # "author body 1-30 Reply 1154 View 53 replies". Strip the author and
        # the action suffix before validation.
        add_candidate(clean_text(element.get_text(" ", strip=True)), "full_card")

    if not candidates:
        return ""

    return max(candidates, key=_score_tiktok_text_candidate)


def _clean_tiktok_comment_body_candidate(
    text: str,
    *,
    author: str | None = None,
    timestamp_text: str | None = None,
) -> str:
    cleaned = clean_text(text)
    if not cleaned:
        return ""

    # Remove repeated whitespace and zero-width residues common in copied DOM.
    cleaned = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", cleaned)
    cleaned = clean_text(cleaned)

    # Drop known author prefix when the whole comment card text is returned.
    if author:
        author_clean = clean_text(author)
        if author_clean:
            cleaned = re.sub(
                rf"^{re.escape(author_clean)}(?:\s+@?[A-Za-z0-9._-]{{2,32}})?\s+",
                "",
                cleaned,
                flags=re.IGNORECASE,
            ).strip()

    # Drop handle prefix if author extraction returned the handle as text.
    cleaned = re.sub(r"^@[A-Za-z0-9._-]{2,32}\s+", "", cleaned).strip()

    # TikTok action row often appears as: "1-30 Reply 1154 View 53 replies" or
    # "3d ago Reply 67 View 3 replies". Remove everything from the timestamp
    # + Reply suffix onward.
    time_pattern = r"(?:\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-/.]\d{1,2}(?:[-/.]\d{2,4})?|\d+\s*(?:s|sec|m|min|h|hr|d|day|w|wk|mo|month|y|yr)s?\s*(?:ago)?|just now|today|yesterday)"
    cleaned = re.sub(
        rf"\s+{time_pattern}\s+Reply\b.*$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()

    if timestamp_text:
        ts = clean_text(timestamp_text)
        if ts:
            cleaned = re.sub(rf"\s+{re.escape(ts)}\s+Reply\b.*$", "", cleaned, flags=re.IGNORECASE).strip()
            cleaned = re.sub(rf"\s+{re.escape(ts)}$", "", cleaned, flags=re.IGNORECASE).strip()

    # If there is no timestamp in the copied text, still remove a trailing
    # action row while preserving comments that contain the word "reply" inside
    # a normal sentence.
    cleaned = re.sub(
        r"\s+Reply\s+(?:\d+(?:\.\d+)?\s*[kmbKMB]?\s*)?(?:View\s+\d+(?:\.\d+)?\s*[kmbKMB]?\s+repl(?:y|ies))?\s*$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()
    cleaned = re.sub(r"\s+View\s+\d+(?:\.\d+)?\s*[kmbKMB]?\s+repl(?:y|ies)\s*$", "", cleaned, flags=re.IGNORECASE).strip()

    # Remove common leading/trailing UI tokens that survive fragment cloning.
    cleaned = re.sub(r"^(?:Reply|Like|View replies|Translate)\s+", "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"\s+(?:Reply|Like|Share|Translate)$", "", cleaned, flags=re.IGNORECASE).strip()

    return clean_text(cleaned)


def _extract_clean_tiktok_text(node: Tag) -> str:
    fragment = BeautifulSoup(str(node), "html.parser")
    for noisy in fragment.select(
        "button, svg, img, picture, video, source, style, script, "
        "[aria-hidden='true'], [role='button'], "
        "[data-e2e*='like' i], [data-e2e*='reply' i], [data-e2e*='share' i], "
        "[class*='Like' i], [class*='Action' i], [class*='Button' i], "
        "[class*='Time' i], [class*='CreatedTime' i], [class*='UserName' i], "
        "[class*='Author' i], [class*='Avatar' i]"
    ):
        noisy.decompose()
    return clean_text(fragment.get_text(" ", strip=True))



def _extract_leaf_text_candidates(element: Tag) -> list[str]:
    candidates: list[str] = []
    for node in element.select("p, span, div, strong"):
        if not isinstance(node, Tag):
            continue
        if _node_has_noise_context(node):
            continue
        text = _extract_clean_tiktok_text(node)
        if not text:
            continue
        if len(text) > 600:
            continue
        if _looks_like_tiktok_noise(text):
            continue
        candidates.append(text)
    return candidates



def _score_tiktok_text_candidate(text: str) -> tuple[int, int, int, int, int, int]:
    cleaned = clean_text(text)
    has_sentence_punctuation = 1 if re.search(r"[.!?。！？,，]", cleaned) else 0
    has_cjk = 1 if re.search(r"[\u4e00-\u9fff]", cleaned) else 0
    has_ui = 1 if _TIKTOK_UI_TOKEN_RE.search(cleaned) else 0
    has_action_tail = 1 if re.search(r"\bReply\b|\bView\s+\d+\s+repl", cleaned, re.IGNORECASE) else 0
    # Upper bound bumped from 280 to 1500. Real TikTok comments routinely run
    # 300-1000 chars, and the previous ceiling caused the scorer to prefer a
    # short candidate (plausible_len=1) over a longer single comment
    # (plausible_len=0) even when the longer one was the actual full text.
    # Wrappers that bundle multiple replies are still penalised via -has_ui
    # and -has_action_tail; the 1500 cap keeps absurdly large blobs out.
    plausible_len = 1 if 2 <= len(cleaned) <= 1500 else 0
    return (-has_ui, -has_action_tail, plausible_len, has_sentence_punctuation, has_cjk, len(cleaned))


def _looks_like_tiktok_comment_text(text: str) -> bool:
    cleaned = clean_text(text)
    if not cleaned:
        return False
    if _looks_like_tiktok_noise(cleaned):
        return False

    # Accept short real replies such as "lol", "yes", "same", or Chinese short
    # comments, while rejecting bare UI labels above.
    if re.search(r"[\u4e00-\u9fff]", cleaned) and len(cleaned) >= 2:
        return True
    if len(cleaned) >= 3 and len(cleaned.split()) <= 4:
        return not _TIKTOK_TIMESTAMP_RE.fullmatch(cleaned)
    return looks_like_comment(cleaned)



def _looks_like_tiktok_noise(text: str) -> bool:
    lowered = clean_text(text).lower()
    if not lowered:
        return True
    if _TIKTOK_UI_TOKEN_RE.fullmatch(lowered):
        return True
    if _TIKTOK_TIMESTAMP_RE.fullmatch(lowered):
        return True
    if _TIKTOK_NOISE_CONTAINS_RE.search(lowered):
        return True
    if re.fullmatch(r"[\d,.]+\s*[kmb]?", lowered):
        return True
    if re.fullmatch(r"@[a-z0-9._-]{2,32}", lowered) and " " not in lowered:
        # A bare handle is metadata, not a comment body. Plain short words like
        # "same" or "yes" are valid TikTok replies and must be kept.
        return True
    return False



def _extract_tiktok_author(element: Tag) -> str | None:
    for selector in TIKTOK_AUTHOR_SELECTORS:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            text = clean_text(node.get("title") or node.get("aria-label") or node.get_text(" ", strip=True))
            text = _clean_tiktok_author(text)
            if text:
                return text
    return None



def _extract_tiktok_handle(element: Tag) -> str | None:
    for node in element.select("a[href^='/@'], a[href*='tiktok.com/@']"):
        href = clean_text(node.get("href") or "")
        match = _TIKTOK_HANDLE_RE.search(href)
        if match:
            return f"@{match.group(1)}"

        text = clean_text(node.get_text(" ", strip=True))
        if text.startswith("@") and len(text) > 1:
            return text
    return None



def _clean_tiktok_author(text: str) -> str:
    cleaned = clean_text(text)
    if not cleaned:
        return ""

    # A common structure combines display name, handle, and follow button text.
    cleaned = re.split(r"\s+(?:Follow|Following|Friends)\b", cleaned, maxsplit=1, flags=re.IGNORECASE)[0]
    cleaned = re.sub(r"\s*@\w[\w._-]+.*$", "", cleaned).strip()
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" ·•|-")

    lowered = cleaned.lower()
    if not cleaned:
        return ""
    if cleaned.startswith("@"):
        return ""
    if _TIKTOK_UI_TOKEN_RE.fullmatch(lowered):
        return ""
    if _TIKTOK_TIMESTAMP_RE.fullmatch(lowered):
        return ""
    if len(cleaned) > 80 or len(cleaned.split()) > 8:
        return ""
    return cleaned



def _extract_tiktok_timestamp(element: Tag) -> str | None:
    for selector in TIKTOK_TIME_SELECTORS:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            text = clean_text(
                node.get("datetime")
                or node.get("title")
                or node.get("aria-label")
                or node.get_text(" ", strip=True)
            )
            if not text:
                continue
            if _looks_like_tiktok_time_text(text):
                return text

    # TikTok often renders dates as short sibling spans such as "3d" or "4-12".
    for node in element.select("span, div"):
        if not isinstance(node, Tag):
            continue
        if _node_has_noise_context(node):
            continue
        text = clean_text(node.get_text(" ", strip=True))
        if _looks_like_tiktok_time_text(text):
            return text

    return None



def _looks_like_tiktok_time_text(text: str) -> bool:
    cleaned = clean_text(text).lower()
    if not cleaned or len(cleaned) > 32:
        return False
    if _TIKTOK_TIMESTAMP_RE.fullmatch(cleaned):
        return True
    if re.fullmatch(r"\d{1,2}-\d{1,2}", cleaned):
        return True
    return False



def _extract_tiktok_likes(element: Tag) -> int:
    best = 0
    seen: set[str] = set()

    for selector in TIKTOK_LIKE_SELECTORS:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            if not _node_has_like_context(node):
                continue

            for value in _collect_tiktok_like_values(node):
                normalized = clean_text(value).lower()
                if not normalized or normalized in seen:
                    continue
                seen.add(normalized)
                parsed = _parse_tiktok_like_text(value, allow_bare_number=True)
                if parsed is not None:
                    best = max(best, parsed)

    return best



def _collect_tiktok_like_values(node: Tag) -> list[str]:
    values: list[str] = []
    for attr in ("aria-label", "title", "data-count", "data-e2e", "value"):
        value = node.get(attr)
        if isinstance(value, str) and clean_text(value):
            values.append(value)
    text = clean_text(node.get_text(" ", strip=True))
    if text:
        values.append(text)
    return values



def _parse_tiktok_like_text(value: str | None, *, allow_bare_number: bool = False) -> int | None:
    lowered = clean_text(value).lower()
    if not lowered:
        return None

    if any(marker in lowered for marker in ("reply", "share", "comment", "view", "repost")):
        if not re.search(r"\blikes?\b|digg", lowered):
            return None

    lowered = lowered.replace(",", "")

    has_like_marker = re.search(r"\blikes?\b|digg", lowered) is not None
    if not has_like_marker and not allow_bare_number:
        return None

    explicit_match = re.search(r"(\d+(?:\.\d+)?)\s*([kmb])?\s*(?:likes?|digg)", lowered)
    if explicit_match:
        return parse_compact_number(f"{explicit_match.group(1)}{explicit_match.group(2) or ''}") or 0

    explicit_match = re.search(r"(?:likes?|digg)\D{0,8}(\d+(?:\.\d+)?)\s*([kmb])?", lowered)
    if explicit_match:
        return parse_compact_number(f"{explicit_match.group(1)}{explicit_match.group(2) or ''}") or 0

    if allow_bare_number:
        bare_match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([kmb])?", lowered)
        if bare_match:
            return parse_compact_number(f"{bare_match.group(1)}{bare_match.group(2) or ''}") or 0

    return 0 if lowered in {"like", "likes"} else None



def _has_tiktok_like_marker(element: Tag) -> bool:
    for selector in TIKTOK_LIKE_SELECTORS:
        node = element.select_one(selector)
        if isinstance(node, Tag) and _node_has_like_context(node):
            return True
    return False



def _node_has_like_context(node: Tag) -> bool:
    context = f"{_node_signature(node)} {_attr_blob(node)}".lower()
    return re.search(r"like|digg", context, re.IGNORECASE) is not None



def _node_has_noise_context(node: Tag) -> bool:
    context = f"{_node_signature(node)} {_attr_blob(node)}".lower()
    return re.search(
        r"avatar|author|username|user-name|time|date|like|reply|share|button|action|toolbar|footer|music|sound",
        context,
        re.IGNORECASE,
    ) is not None



def _extract_tiktok_comment_id(element: Tag) -> str | None:
    for attr in (
        "data-comment-id",
        "data-id",
        "id",
        "cid",
        "comment-id",
        "data-e2e-id",
    ):
        value = clean_text(element.get(attr) or "")
        if value and not value.lower().startswith("comment-"):
            return value
        if value and value.lower().startswith("comment-"):
            return value

    # Avoid using arbitrary /video/<id> links as comment ids. Comment cards may
    # contain links to the current video or mentioned videos.
    for node in element.select("a[href*='comment']"):
        href = clean_text(node.get("href") or "")
        match = re.search(r"(?:comment|cid)[=/](\d+)", href)
        if match:
            return match.group(1)

    return None



def _is_tiktok_reply(element: Tag) -> bool:
    context = f"{_node_signature(element)} {_attr_blob(element)}".lower()
    if re.search(r"reply|sub-comment|subcomment|level-2", context, re.IGNORECASE):
        return True

    for parent in element.parents:
        if not isinstance(parent, Tag):
            continue
        parent_context = f"{_node_signature(parent)} {_attr_blob(parent)}".lower()
        if re.search(r"reply-list|sub-comment|subcomment", parent_context, re.IGNORECASE):
            return True
        if re.search(r"comment-list|commentlist", parent_context, re.IGNORECASE):
            break

    return False



def _extract_video_id(url: str) -> str | None:
    match = _TIKTOK_VIDEO_ID_RE.search(url or "")
    return match.group(1) if match else None



def _select_first_text(element: Tag, selectors: tuple[str, ...]) -> str:
    for selector in selectors:
        node = element.select_one(selector)
        if isinstance(node, Tag):
            text = clean_text(node.get_text(" ", strip=True))
            if text:
                return text
    return ""



def _node_signature(node: Tag) -> str:
    classes = " ".join(node.get("class", [])[:4]) if isinstance(node.get("class"), list) else clean_text(str(node.get("class") or ""))
    node_id = clean_text(str(node.get("id") or ""))
    data_e2e = clean_text(str(node.get("data-e2e") or ""))
    role = clean_text(str(node.get("role") or ""))
    return clean_text(f"{node.name or ''} {classes} {node_id} {data_e2e} {role}").lower()



def _attr_blob(node: Tag) -> str:
    if not getattr(node, "attrs", None):
        return ""
    parts: list[str] = []
    for key, value in node.attrs.items():
        if isinstance(value, list):
            value = " ".join(str(item) for item in value)
        elif value is None:
            value = ""
        parts.append(f"{key}={value}")
    return clean_text(" ".join(parts)).lower()



def _tiktok_dedupe_key(comment: CommentItem) -> str:
    author = clean_text((comment.user or {}).get("display_name") or "").lower()
    text = clean_text(comment.text).lower()
    timestamp = clean_text(comment.timestamp or "").lower()
    cid = clean_text(comment.source_comment_id or "").lower()
    return "|".join(part for part in (cid, author, text, timestamp) if part)
