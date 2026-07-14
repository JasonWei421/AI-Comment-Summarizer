"""
Bilibili-specific normal/basic scraping helpers.

Key fixes in this version:
1. Do not treat thread-level containers as single comments.
2. Avoid parsing reply counts / timestamps / operation buttons as likes.
3. Do not truncate real comment text merely because it contains the word "回复".
4. Keep existing debug logs and public function signature unchanged.
"""

from __future__ import annotations

import logging
import re

from bs4 import BeautifulSoup, Tag

from ...config.scraper_models import CommentItem
from ...utils.scraper_utils import (
    apply_rank,
    clean_text,
    dedupe_comments,
    looks_like_comment,
    normalize_timestamp,
)
from ..shared.common import select_first_text

logger = logging.getLogger(__name__)


def _bilibili_debug(stage: str, **fields):
    logger.info("[SCRAPER DEBUG][bilibili_%s] %s", stage, fields)


_BILIBILI_METADATA_TAIL_RE = re.compile(
    r"(?:\s*(?:20\d{2}[-/.]\d{1,2}[-/.]\d{1,2}\s+\d{1,2}:\d{2}).*)$"
)
_BILIBILI_REPLY_COUNT_RE = re.compile(r"\s*(?:\u5171\d+\u6761\u56de\u590d.*)$")

# Important:
# Do NOT include a bare "回复" token here. Real Bilibili comments often contain
# the word naturally. Using it as a hard UI delimiter truncates valid comments.
#
# Several tokens below ("点赞", "分享", "展开", "收起") are also two-character
# everyday Chinese words that show up inside natural prose ("请点点赞叭",
# "可以分享给朋友"). The cleanup logic below uses these only as ANCHORED
# leading/trailing-run patterns — never as mid-text delimiters — to avoid
# truncating real comments that happen to mention them.
# Bidirectional UI tokens — button labels Bilibili renders both before
# and after comment content, so they're stripped from either end.
_BILIBILI_UI_TOKENS_BODY = (
    "\\u590d\\u5236\\u94fe\\u63a5|"      # 复制链接
    "\\u52a0\\u5165\\u9ed1\\u540d\\u5355|"  # 加入黑名单
    "\\u4e3e\\u62a5|"                      # 举报
    "\\u67e5\\u770b\\u56de\\u590d|"        # 查看回复
    "\\u70b9\\u51fb\\u67e5\\u770b|"        # 点击查看
    "\\u5171\\d+\\u6761\\u56de\\u590d|"    # 共N条回复
    "\\u5c55\\u5f00|"                      # 展开
    "\\u6536\\u8d77|"                      # 收起
    "\\u70b9\\u8d5e|"                      # 点赞
    "\\u5206\\u4eab"                       # 分享
)

# Leading-only UI tokens — badges Bilibili renders ONLY before the
# comment body, never as a trailing button. "置顶" (Pinned) is the
# canonical example: it's a one-line status flag the platform prepends
# to the OP's pinned comment. Splitting these out from the bidirectional
# list protects natural sentences ending in the same word
# ("希望管理员置顶") from being truncated.
_BILIBILI_UI_LEADING_ONLY_BODY = (
    "\\u7f6e\\u9876"                       # 置顶
)

_BILIBILI_UI_TOKENS_RE = re.compile("(?:" + _BILIBILI_UI_TOKENS_BODY + ")")

# Anchored-run patterns for trimming UI button noise from comment text.
# Trailing form requires a separator (whitespace / punctuation) BEFORE
# each token, which means a token glued to prose ("请点点赞叭") doesn't
# match — only buttons rendered as a tail strip ("评论 点赞 分享") do.
# Leading form is the mirror: zero or more separators between successive
# UI tokens at the start of the text. Both anchor with ^ / $ so the
# regex never fires on mid-text occurrences.
_BILIBILI_UI_TRAILING_RE = re.compile(
    r"(?:[\s,.;:|/-]+(?:" + _BILIBILI_UI_TOKENS_BODY + r"))+\s*$"
)
_BILIBILI_UI_LEADING_RE = re.compile(
    r"^\s*(?:(?:"
    + _BILIBILI_UI_TOKENS_BODY
    + "|"
    + _BILIBILI_UI_LEADING_ONLY_BODY
    + r")[\s,.;:|/-]*)+"
)
_BILIBILI_PROFILE_LINE_RE = re.compile(
    r"(?:\bno\.?\s*\d{3,}\b|uid\s*[:\uff1a]?\s*\d{4,})",
    re.IGNORECASE,
)

# Only single-comment containers should be here. Thread-level containers can
# contain root + child replies and must not be parsed as one comment.
BILIBILI_COMMENT_CONTAINERS = (
    "bili-comment-renderer",
    ".reply-list .reply-item",
    ".reply-list .sub-reply-item",
    "#commentapp .reply-item",
    "#commentapp .sub-reply-item",
    ".list-item.reply-wrap",
    ".comment-item",
    ".comment-list .item",
    ".bili-comment-renderer",
    "[class*='reply-item']",
    "[class*='comment-item']",
)

BILIBILI_CONTENT_SELECTORS = (
    "#content .text",
    "#content .desc",
    "#content",
    ".reply-content-container .reply-content",
    ".reply-content-warp .reply-content",
    ".reply-content",
    ".root-reply",
    "[class*='reply-content']",
    "[class*='comment-content']",
    ".content .text",
    ".content .desc",
    ".content",
    ".text",
    ".desc",
)

BILIBILI_AUTHOR_SELECTORS = (
    "#header .user-name",
    ".user-name",
    ".sub-user-name",
    ".user-name-warp a",
    ".user-name-warp",
    "[class*='user-name']",
    ".name",
)

BILIBILI_TIME_SELECTORS = (
    "#pubdate",
    ".reply-time",
    ".sub-reply-time",
    "[class*='reply-time']",
    "[class*='time']",
    "time",
)

# Keep this intentionally narrow. Broad selectors such as .reply-action,
# .reply-info, [class*='action'], and .count easily capture reply counts,
# timestamps, floor numbers, share/report buttons, etc.
BILIBILI_LIKE_SELECTORS = (
    "#footer #like",
    "#like",
    "button[id='like']",
    "bili-comment-action-buttons-renderer #like",
    ".reply-like",
    ".like .text",
    ".like-count",
    "[class*='reply-like']",
    "[class*='like-count']",
    "[aria-label*='赞']",
    "[title*='赞']",
    "[aria-label*='like' i]",
    "[title*='like' i]",
)

_CONTENT_CLEAN_SELECTORS = (
    "#header",
    "#footer",
    "#pubdate",
    "#like",
    "#dislike",
    "#reply",
    "bili-comment-action-buttons-renderer",
    "bili-avatar",
    "#user-avatar",
    "[data-user-profile-id]",
    "[data-user-profile-spmid-follow]",
    ".user-name",
    ".sub-user-name",
    ".user-name-warp",
    ".reply-time",
    ".sub-reply-time",
    "[class*='reply-time']",
    "[class*='time']",
)


def scrape_bilibili_comments(html: str, max_comments: int = 100) -> list[CommentItem]:
    if not html or max_comments <= 0:
        return []

    soup = BeautifulSoup(html, "html.parser")
    comments: list[CommentItem] = []
    seen_keys: set[str] = set()
    candidate_count = 0
    skipped_thread_count = 0

    for selector in BILIBILI_COMMENT_CONTAINERS:
        for element in soup.select(selector):
            if not isinstance(element, Tag):
                continue

            candidate_count += 1
            if len(comments) >= max_comments:
                break

            if _is_bilibili_thread_container(element):
                skipped_thread_count += 1
                continue

            text = _extract_bilibili_text(element)
            if not text or not _looks_like_bilibili_comment(text):
                continue
            if _looks_like_bilibili_noise(text):
                continue

            author = select_first_text(element, BILIBILI_AUTHOR_SELECTORS) or None
            timestamp_text = select_first_text(element, BILIBILI_TIME_SELECTORS)
            likes = _extract_bilibili_like_count(element)

            source_comment_id = (
                element.get("data-id")
                or element.get("rpid")
                or element.get("data-rpid")
                or element.get("data-reply-id")
                or element.get("id")
            )

            dedupe_key = "|".join(
                filter(
                    None,
                    [
                        clean_text(author).lower() if author else "",
                        clean_text(text).lower(),
                        clean_text(timestamp_text).lower(),
                        source_comment_id or "",
                    ],
                )
            )
            if dedupe_key in seen_keys:
                continue
            seen_keys.add(dedupe_key)

            classes = " ".join(element.get("class", []))
            is_reply = (
                "sub-reply-item" in classes
                or "sub-reply" in classes
                or selector.endswith(".sub-reply-item")
            )

            comments.append(
                CommentItem(
                    source_comment_id=source_comment_id,
                    text=text,
                    timestamp=normalize_timestamp(timestamp_text) if timestamp_text else None,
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
                        "platform": "Bilibili",
                        "source": "dom",
                        "selector": selector,
                    },
                )
            )

        if len(comments) >= max_comments:
            break

    _bilibili_debug(
        "extraction",
        candidate_count=candidate_count,
        skipped_thread_count=skipped_thread_count,
        parsed_count=len(comments),
    )

    return apply_rank(dedupe_comments(comments)[:max_comments])


def _is_bilibili_thread_container(element: Tag) -> bool:
    tag_name = (element.name or "").lower()
    classes = " ".join(element.get("class", [])).lower()

    if tag_name == "bili-comment-thread-renderer":
        return True
    if "bili-comment-thread-renderer" in classes:
        return True

    # Generic containers can wrap multiple actual comments. If a candidate has
    # multiple nested comment/reply containers, skip it as a wrapper.
    nested_comment_count = len(
        element.select(
            "bili-comment-renderer, .reply-item, .sub-reply-item, "
            ".bili-comment-renderer, [class*='reply-item'], [class*='comment-item']"
        )
    )
    return nested_comment_count > 1


def _extract_bilibili_text(element: Tag) -> str:
    content_nodes = _collect_content_nodes(element)
    if not content_nodes:
        return ""

    candidates: list[str] = []
    seen: set[str] = set()

    for node in content_nodes:
        text = _clean_bilibili_comment_text(_extract_clean_content_text(node))
        if not text:
            continue
        lowered = text.lower()
        if lowered in seen:
            continue
        seen.add(lowered)
        if _looks_like_bilibili_noise(text):
            continue
        candidates.append(text)

    if not candidates:
        return ""

    return max(candidates, key=_score_bilibili_text_candidate)


def _collect_content_nodes(element: Tag) -> list[Tag]:
    nodes: list[Tag] = []
    seen: set[int] = set()

    for selector in BILIBILI_CONTENT_SELECTORS:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            marker = id(node)
            if marker in seen:
                continue
            seen.add(marker)
            nodes.append(node)

    return nodes


def _extract_clean_content_text(node: Tag) -> str:
    fragment = BeautifulSoup(str(node), "html.parser")
    for selector in _CONTENT_CLEAN_SELECTORS:
        for noisy in fragment.select(selector):
            noisy.decompose()
    return clean_text(fragment.get_text(" ", strip=True))


def _clean_bilibili_comment_text(text: str) -> str:
    cleaned = clean_text(text)
    if not cleaned:
        return ""

    cleaned = _BILIBILI_METADATA_TAIL_RE.sub("", cleaned).strip()
    cleaned = _BILIBILI_REPLY_COUNT_RE.sub("", cleaned).strip()

    # Strip a trailing run of UI buttons ("评论文本 点赞 分享 举报") and a
    # leading run ("举报 复制链接 评论文本"). Both regexes are anchored to
    # the start / end of the string and require punctuation/whitespace
    # between tokens, which is what protects natural-prose mentions of
    # these words from being truncated. The previous implementation used
    # `re.search` (any position) and would chop "请点点赞叭" mid-sentence
    # because "点赞" matched anywhere.
    cleaned = _BILIBILI_UI_TRAILING_RE.sub("", cleaned).rstrip(" ,.;:|/-")
    cleaned = _BILIBILI_UI_LEADING_RE.sub("", cleaned).lstrip(" ,.;:|/-")

    if (
        _BILIBILI_PROFILE_LINE_RE.search(cleaned)
        and not re.search(r"[\u4e00-\u9fff]", cleaned)
        and len(cleaned) <= 40
    ):
        return ""

    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in {'"', "'"}:
        cleaned = cleaned[1:-1].strip()

    return cleaned


def _score_bilibili_text_candidate(text: str) -> tuple[int, int, int, int, int, int]:
    has_chinese = 1 if re.search(r"[\u4e00-\u9fff]", text) else 0
    has_sentence_punctuation = 1 if re.search(r"[,.!?\u3002\uff01\uff1f\uff0c]", text) else 0
    has_profile_marker = 1 if _BILIBILI_PROFILE_LINE_RE.search(text) else 0
    has_ui_markers = 1 if _BILIBILI_UI_TOKENS_RE.search(text) else 0
    has_timestamp = 1 if _BILIBILI_METADATA_TAIL_RE.search(text) else 0

    return (
        has_chinese,
        has_sentence_punctuation,
        -has_profile_marker,
        -has_ui_markers,
        -has_timestamp,
        len(text),
    )


def _extract_bilibili_like_count(element: Tag) -> int:
    best_score = 0
    seen: set[str] = set()

    for selector in BILIBILI_LIKE_SELECTORS:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            if not _is_likely_bilibili_like_node(node):
                continue

            for value in _collect_bilibili_like_values(node):
                normalized = clean_text(value).lower()
                if not normalized or normalized in seen:
                    continue
                seen.add(normalized)
                parsed = _parse_bilibili_like_text(value)
                if parsed is not None:
                    best_score = max(best_score, parsed)

    return best_score


def _is_likely_bilibili_like_node(node: Tag) -> bool:
    node_class = node.get("class", [])
    attrs_blob = " ".join(
        [
            node.get("id", "") or "",
            node.get("class", "") if isinstance(node_class, str) else " ".join(node_class),
            node.get("aria-label", "") or "",
            node.get("title", "") or "",
        ]
    ).lower()
    text = clean_text(node.get_text(" ", strip=True)).lower()
    blob = f"{attrs_blob} {text}"

    if "dislike" in blob or "踩" in blob:
        return False
    if "reply" in blob and "like" not in blob and "赞" not in blob:
        return False
    if "回复" in blob and "赞" not in blob and "like" not in blob:
        return False
    if "分享" in blob or "举报" in blob:
        return False

    return "like" in blob or "赞" in blob or node.get("id") == "like"


def _collect_bilibili_like_values(node: Tag) -> list[str]:
    values: list[str] = []

    for attr in (
        "aria-label",
        "title",
        "data-count",
        "data-like",
        "data-like-count",
        "data-num",
        "data-vote",
        "data-value",
    ):
        value = node.get(attr)
        if isinstance(value, str) and clean_text(value):
            values.append(value)

    text = clean_text(node.get_text(" ", strip=True))
    if text:
        values.append(text)

    return values


def _parse_bilibili_like_text(text: str) -> int | None:
    raw = clean_text(text)
    lowered = raw.lower()
    if not lowered:
        return None

    # Reject common non-like numeric strings before removing the like token.
    non_like_markers = (
        "回复",
        "reply",
        "评论",
        "comment",
        "分享",
        "share",
        "举报",
        "report",
        "发布",
        "时间",
        "uid",
        "no.",
        "楼",
        "共",
    )
    has_like_marker = "赞" in lowered or "like" in lowered
    if any(marker in lowered for marker in non_like_markers) and not has_like_marker:
        return None

    if re.search(r"20\d{2}[-/.]\d{1,2}[-/.]\d{1,2}", lowered):
        return None

    cleaned = lowered.replace(",", "").replace("\uff0c", "")
    cleaned = re.sub(r"\blikes?\b", "", cleaned, flags=re.IGNORECASE)
    cleaned = cleaned.replace("点赞", "").replace("赞", "").strip()

    if cleaned in {"", "-"}:
        return 0

    # The remaining content must be only a number plus an optional compact unit.
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([kmbw\u4e07\u4ebf]?)", cleaned)
    if not match:
        return None

    number = match.group(1)
    unit = match.group(2)
    multiplier = {
        "": 1,
        "k": 1_000,
        "m": 1_000_000,
        "b": 1_000_000_000,
        "w": 10_000,
        "\u4e07": 10_000,
        "\u4ebf": 100_000_000,
    }.get(unit, 1)

    try:
        return int(float(number) * multiplier)
    except ValueError:
        return None


def _looks_like_bilibili_noise(text: str) -> bool:
    lowered = text.lower()
    if "@font-face" in lowered:
        return True
    if "font-family" in lowered and "src:" in lowered and "url(" in lowered:
        return True
    if "/activity.hdslb.com/" in lowered:
        return True
    if _BILIBILI_PROFILE_LINE_RE.search(lowered) and len(lowered) <= 32:
        return True
    return False


def _looks_like_bilibili_comment(text: str) -> bool:
    compact = clean_text(text)
    if not compact:
        return False
    if _looks_like_bilibili_noise(compact):
        return False
    if looks_like_comment(compact):
        return True
    if re.search(r"[\u4e00-\u9fff]", compact) and len(compact) >= 4:
        return True
    return False
