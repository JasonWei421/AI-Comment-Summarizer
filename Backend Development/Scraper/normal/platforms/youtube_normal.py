"""
YouTube-specific normal/basic scraping helpers.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from bs4 import BeautifulSoup, Tag

from ...config.scraper_models import CommentItem
from ...utils.scraper_utils import (
    clean_text,
    extract_runs_text,
    extract_vote_count,
    classify_comment_like_text,
    normalize_timestamp,
    parse_compact_number,
)

logger = logging.getLogger(__name__)

_YOUTUBE_INITIAL_DATA_PATTERNS = (
    r"var\s+ytInitialData\s*=\s*({.*?});",
    r"window\[['\"]ytInitialData['\"]\]\s*=\s*({.*?});",
    r'"ytInitialData"\s*:\s*({.*?})\s*,\s*"metadata"',
)

# Prefer single-comment nodes first.
# Keep ytd-comment-thread-renderer only as a fallback, because it is a parent
# container and may include replies / buttons / repeated child nodes.
_YOUTUBE_THREAD_SELECTORS = (
    "ytd-comment-view-model",
    "ytd-comment-renderer",
    "ytd-comment-thread-renderer",
)

_YOUTUBE_TEXT_SELECTORS = (
    "#content-text",
    "yt-attributed-string#content-text",
    "#content yt-attributed-string",
    "yt-attributed-string[slot='content']",
    "#expander #content-text",
    ".yt-core-attributed-string",
)

_YOUTUBE_AUTHOR_SELECTORS = (
    "#author-text span",
    "#author-text",
    "a#author-text span",
    "a#author-text",
    "#header-author #author-text",
)

_YOUTUBE_TIME_SELECTORS = (
    "#published-time-text a",
    "#published-time-text",
    "a[href*='lc=']",
)

# High-confidence like selectors first.
_YOUTUBE_DIRECT_LIKE_SELECTORS = (
    "#vote-count-middle",
    "#toolbar #vote-count-middle",
    "#like-count",
)

# Lower-confidence fallbacks. These can include aria-labels with other numbers,
# so they are only used if direct selectors fail.
_YOUTUBE_ARIA_LIKE_SELECTORS = (
    "button[aria-label*='like']",
    "button[aria-label*='likes']",
    "button[aria-label*='点赞']",
    "button[aria-label*='喜歡']",
    "span[aria-label*='like']",
    "span[aria-label*='likes']",
    "span[aria-label*='点赞']",
    "span[aria-label*='喜歡']",
)

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]")


def _preview(text: Any, limit: int = 120) -> str:
    cleaned = clean_text(text)
    if not cleaned:
        return ""
    return cleaned[:limit]


def extract_youtube_initial_data(html: str) -> dict[str, Any] | None:
    html = html or ""
    logger.info(
        "[YT DEBUG][initial_data_extract] html_bytes=%s has_ytInitialData=%s has_commentRenderer=%s",
        len(html),
        "ytInitialData" in html,
        "commentRenderer" in html,
    )

    for idx, pattern in enumerate(_YOUTUBE_INITIAL_DATA_PATTERNS, start=1):
        match = re.search(pattern, html, flags=re.DOTALL)
        if not match:
            logger.info("[YT DEBUG][initial_data_extract] pattern_%s matched=False", idx)
            continue

        raw = match.group(1)
        logger.info(
            "[YT DEBUG][initial_data_extract] pattern_%s matched=True payload_chars=%s payload_preview=%r",
            idx,
            len(raw),
            raw[:160],
        )

        try:
            payload = json.loads(raw)
            logger.info(
                "[YT DEBUG][initial_data_extract] pattern_%s json_load_ok=True top_keys=%s",
                idx,
                list(payload.keys())[:10] if isinstance(payload, dict) else None,
            )
            return payload
        except json.JSONDecodeError as exc:
            logger.info(
                "[YT DEBUG][initial_data_extract] pattern_%s json_load_ok=False error=%s",
                idx,
                exc,
            )
            continue

    logger.info("[YT DEBUG][initial_data_extract] no_valid_payload_found=True")
    return None


def collect_youtube_comments(node: Any) -> list[CommentItem]:
    comments: list[CommentItem] = []

    if isinstance(node, dict):
        renderer = node.get("commentRenderer")
        if isinstance(renderer, dict):
            comment = _parse_youtube_comment_renderer(renderer)
            if comment:
                comments.append(comment)

        for value in node.values():
            comments.extend(collect_youtube_comments(value))

    elif isinstance(node, list):
        for item in node:
            comments.extend(collect_youtube_comments(item))

    return comments


def parse_youtube_dom(html: str, max_comments: int) -> list[dict]:
    html = html or ""
    soup = BeautifulSoup(html, "html.parser")

    comments: list[dict] = []
    seen: set[str] = set()

    candidate_count = 0
    skipped_not_comment = 0
    skipped_duplicate = 0
    empty_text_count = 0

    sample_rejects: list[dict[str, str]] = []
    selector_hit_counts: dict[str, int] = {}

    logger.info(
        "[YT DEBUG][dom_parse_start] html_bytes=%s has_thread_renderer=%s has_view_model=%s has_comment_renderer=%s has_content_text=%s",
        len(html),
        "ytd-comment-thread-renderer" in html,
        "ytd-comment-view-model" in html,
        "ytd-comment-renderer" in html,
        "content-text" in html,
    )

    for selector in _YOUTUBE_THREAD_SELECTORS:
        nodes = soup.select(selector)
        selector_hit_counts[selector] = len(nodes)

        logger.info(
            "[YT DEBUG][dom_selector] selector=%r hit_count=%s",
            selector,
            len(nodes),
        )

        for raw_node in nodes:
            if len(comments) >= max_comments:
                break

            if not isinstance(raw_node, Tag):
                continue

            candidate_count += 1

            comment_scope = _resolve_youtube_comment_scope(raw_node)
            text = _extract_first_clean_text(comment_scope, _YOUTUBE_TEXT_SELECTORS)

            if not text:
                empty_text_count += 1
                if len(sample_rejects) < 5:
                    sample_rejects.append(
                        {
                            "reason": "empty_extracted_text",
                            "selector": selector,
                            "preview": _preview(raw_node.get_text(" ", strip=True)),
                        }
                    )
                continue

            is_comment, reason = _is_youtube_comment_text(text)
            if not is_comment:
                skipped_not_comment += 1
                if len(sample_rejects) < 5:
                    sample_rejects.append(
                        {
                            "reason": reason,
                            "selector": selector,
                            "preview": _preview(text),
                        }
                    )
                continue

            author = _extract_first_clean_text(comment_scope, _YOUTUBE_AUTHOR_SELECTORS)
            timestamp_text = _extract_first_clean_text(comment_scope, _YOUTUBE_TIME_SELECTORS)
            source_comment_id = _extract_youtube_comment_id(comment_scope)

            key = _comment_dedupe_key(text=text, author=author, timestamp=timestamp_text)
            if key in seen:
                skipped_duplicate += 1
                continue
            seen.add(key)

            likes = _extract_youtube_likes(comment_scope)

            logger.debug(
                "[YT DEBUG][parsed_comment] selector=%r text=%r author=%r likes=%s timestamp=%r cid=%r",
                selector,
                text[:120],
                author,
                likes,
                timestamp_text,
                source_comment_id,
            )

            comments.append(
                {
                    "text": text,
                    "likes": likes or 0,
                    "timestamp": normalize_timestamp(timestamp_text) if timestamp_text else None,
                    "author": author or None,
                    "is_reply": False,
                    "reply_depth": 0,
                    "parent_comment_id": None,
                    "source_comment_id": source_comment_id,
                    "metadata": {
                        "platform": "YouTube",
                        "source": "dom",
                        "selector": selector,
                        "comment_id": source_comment_id,
                        "author": author or None,
                    },
                }
            )

        if len(comments) >= max_comments:
            break

    logger.info(
        "[YT DEBUG][dom_parse_done] candidate_count=%s parsed_count=%s skipped_not_comment=%s skipped_duplicate=%s empty_text_count=%s selector_hits=%s sample_rejects=%s sample_accepts=%s",
        candidate_count,
        len(comments),
        skipped_not_comment,
        skipped_duplicate,
        empty_text_count,
        selector_hit_counts,
        sample_rejects,
        [c.get("text", "")[:120] for c in comments[:3]],
    )

    logger.info(
        "YouTube parser extraction: source=dom, candidate_count=%s, parsed_count=%s",
        candidate_count,
        len(comments),
    )

    return comments


def _extract_first_clean_text(node: Tag, selectors: tuple[str, ...]) -> str:
    seen: set[str] = set()

    for selector in selectors:
        for candidate in node.select(selector):
            if not isinstance(candidate, Tag):
                continue

            text = clean_text(candidate.get_text(" ", strip=True))
            if not text:
                continue

            lowered = text.lower()
            if lowered in seen:
                continue
            seen.add(lowered)

            if lowered.startswith("translate to "):
                continue
            if lowered in {"show original", "show translation", "translate"}:
                continue

            return text

    return ""


def _resolve_youtube_comment_scope(node: Tag) -> Tag:
    """
    Return the smallest available element that represents a single comment.

    Avoid broad containers such as #body / #main. Those can include replies,
    buttons, and multiple vote counters, which can cause text/like mismatch.
    """
    node_name = (node.name or "").lower()

    if node_name in {"ytd-comment-view-model", "ytd-comment-renderer"}:
        return node

    for selector in (
        ":scope > ytd-comment-view-model",
        ":scope > ytd-comment-renderer",
        ":scope #comment",
    ):
        candidate = node.select_one(selector)
        if isinstance(candidate, Tag):
            return candidate

    return node


def _extract_youtube_likes(node: Tag) -> int:
    """
    Extract likes from the current comment scope.

    Important: do not scan all numbers and return max(). YouTube comment scopes
    may contain reply counts, timestamps, menu labels, or duplicated child nodes.
    Returning the max value can attach the wrong number to the comment.
    """

    # 1. Prefer direct visible vote-count nodes.
    for selector in _YOUTUBE_DIRECT_LIKE_SELECTORS:
        candidate = node.select_one(selector)
        parsed = _parse_like_from_tag(candidate)
        if parsed is not None:
            return parsed

    # 2. Try toolbar-local aria labels.
    toolbar = node.select_one("#toolbar")
    if isinstance(toolbar, Tag):
        for selector in _YOUTUBE_ARIA_LIKE_SELECTORS:
            candidate = toolbar.select_one(selector)
            parsed = _parse_like_from_tag(candidate)
            if parsed is not None:
                return parsed

    # 3. Last resort: aria labels inside the comment scope.
    for selector in _YOUTUBE_ARIA_LIKE_SELECTORS:
        candidate = node.select_one(selector)
        parsed = _parse_like_from_tag(candidate)
        if parsed is not None:
            return parsed

    return 0


def _parse_like_from_tag(candidate: Tag | None) -> int | None:
    if not isinstance(candidate, Tag):
        return None

    for value in (
        candidate.get("aria-label"),
        candidate.get("title"),
        candidate.get_text(" ", strip=True),
    ):
        parsed = _parse_youtube_like_value(value)
        if parsed is not None:
            return parsed

    return None


def _parse_youtube_like_value(value: Any) -> int | None:
    text = clean_text(value)
    if not text:
        return None

    lowered = text.lower()

    # Avoid parsing reply counts or unrelated menu labels as likes.
    negative_markers = (
        "reply",
        "replies",
        "回复",
        "回覆",
        "留言回复",
        "comment",
        "comments",
        "share",
        "save",
    )
    if any(marker in lowered for marker in negative_markers):
        return None

    # Prefer explicit like labels when label text is present.
    has_like_marker = any(
        marker in lowered
        for marker in (
            "like",
            "likes",
            "点赞",
            "喜歡",
            "喜歡次數",
            "like this",
        )
    )

    parsed = parse_compact_number(text)
    if parsed is not None:
        return parsed

    match = re.search(r"\d+(?:[,.]\d+)*(?:\.\d+)?\s*[kmb]?", text, flags=re.IGNORECASE)
    if not match:
        return None

    # If this is a verbose aria label, require it to look like a like label.
    if len(text) > len(match.group(0)) + 4 and not has_like_marker:
        return None

    return parse_compact_number(match.group(0))


def _extract_youtube_comment_id(node: Tag) -> str | None:
    """
    Extract a real YouTube comment id.

    Important:
    Do NOT trust generic HTML id attributes such as id="comment" or id="body".
    Those are structural DOM ids and may repeat across every comment, causing
    dedupe_comments() to collapse many real comments into one.
    """

    # 1. Prefer lc= comment permalink.
    link = node.select_one("a[href*='lc=']")
    if isinstance(link, Tag):
        href = str(link.get("href") or "")
        match = re.search(r"[?&]lc=([^&]+)", href)
        if match:
            candidate = clean_text(match.group(1))
            if _is_valid_youtube_comment_id(candidate):
                return candidate

    # 2. Only trust explicit comment-id style attributes.
    # Do not include plain "id" here.
    for attr in ("comment-id", "data-comment-id", "data-id"):
        value = clean_text(node.get(attr))
        if _is_valid_youtube_comment_id(value):
            return value

    return None


def _is_valid_youtube_comment_id(value: str | None) -> bool:
    value = clean_text(value)
    if not value:
        return False

    lowered = value.lower()

    invalid_values = {
        "comment",
        "comments",
        "body",
        "content",
        "main",
        "header",
        "footer",
        "author",
        "author-text",
        "published-time-text",
        "toolbar",
        "menu",
        "button",
        "replies",
        "reply",
        "container",
        "wrapper",
        "root",
    }
    if lowered in invalid_values:
        return False

    # Too generic / too short to be a stable YouTube comment id.
    if len(value) < 6:
        return False

    return True


def _comment_dedupe_key(*, text: str, author: str, timestamp: str) -> str:
    normalized_text = clean_text(text).lower()
    normalized_author = clean_text(author).lower()
    normalized_timestamp = clean_text(timestamp).lower()

    return "|".join(
        part for part in (normalized_text, normalized_author, normalized_timestamp) if part
    )


def _is_youtube_comment_text(text: str) -> tuple[bool, str]:
    cleaned = clean_text(text)
    if not cleaned:
        return False, "empty"

    is_comment, reason = classify_comment_like_text(cleaned)
    if is_comment:
        return True, "ok"

    # The generic classifier is often too strict for CJK text because CJK
    # comments do not use spaces, so word_count can be 1 even for valid comments.
    if reason.startswith("too_few_words") and _is_cjk_comment_text(cleaned):
        return True, "ok_cjk_short_comment"

    return False, reason


def _is_cjk_comment_text(text: str) -> bool:
    cleaned = clean_text(text)
    if len(cleaned) < 8:
        return False

    cjk_chars = _CJK_RE.findall(cleaned)
    if len(cjk_chars) < 4:
        return False

    lowered = cleaned.lower()
    ui_markers = (
        "translate",
        "show original",
        "show translation",
        "reply",
        "replies",
        "share",
        "save",
        "sort by",
    )
    if any(marker in lowered for marker in ui_markers):
        return False

    return True


def _parse_youtube_comment_renderer(renderer: dict[str, Any]) -> CommentItem | None:
    text = clean_text(extract_runs_text(renderer.get("contentText")))
    is_comment, reason = _is_youtube_comment_text(text)

    if not is_comment:
        logger.info(
            "[YT DEBUG][initial_data_comment_rejected] reason=%s preview=%r comment_id=%s",
            reason,
            _preview(text),
            renderer.get("commentId"),
        )
        return None

    author = extract_runs_text(renderer.get("authorText"))
    published_time = extract_runs_text(renderer.get("publishedTimeText"))
    vote_count = extract_vote_count(renderer)

    return CommentItem(
        source_comment_id=renderer.get("commentId"),
        text=text,
        timestamp=normalize_timestamp(published_time),
        likes=vote_count,
        replies_count=0,
        score=vote_count,
        is_reply=False,
        reply_depth=0,
        user={
            "display_name": author or None,
            "account_age_days": None,
            "country": None,
        },
        metadata={
            "platform": "YouTube",
            "source": "ytInitialData",
            "comment_id": renderer.get("commentId"),
            "author": author or None,
        },
    )