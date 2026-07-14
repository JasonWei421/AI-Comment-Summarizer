"""
共用工具函数。
文本清洗、数字解析、平台识别、去重排序、时间戳标准化等。
"""

from __future__ import annotations

import logging
import re
import json
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

# `dateutil` powers the English-prose date fallback used in
# normalize_timestamp (e.g. "October 5, 2024", "30 March 2024"). It is a
# transitive dependency of several first-class deps (requests via tzlocal in
# some envs, pandas, etc.), but we declare it explicitly in requirements.txt
# so the import is not relying on coincidence. The import is kept optional so
# a stripped-down deployment without dateutil falls back to the pre-existing
# best-effort behavior instead of crashing on import.
try:
    from dateutil import parser as _dateutil_parser  # type: ignore
except ImportError:  # pragma: no cover - exercised only in stripped envs
    _dateutil_parser = None
    # Loud one-time warning at import: silently degrading parsing is what got
    # us into the venv-mismatch debugging round in the first place. Surfacing
    # this on uvicorn startup makes the cause obvious next time a deployment
    # forgets to install the dependency.
    logger.warning(
        "[scraper_utils] python-dateutil is not installed; English prose-date "
        "timestamps (e.g. 'October 5, 2024', '27 February 2026', "
        "'Reviewed in COUNTRY on DATE') will fall through to the raw text and "
        "may not be ISO-normalized. Install with: pip install python-dateutil "
        "(also listed in requirements.txt)."
    )

from ..config.scraper_models import (
    CommentItem,
    DEFAULT_HEADERS,
    DEFAULT_HIGH_ENGAGEMENT_THRESHOLDS,
)


_AMBIGUOUS_SHORT_DATE_RE = re.compile(r"^\d{1,2}[-/.]\d{1,2}$")
_MIN_REASONABLE_EPOCH_SECONDS = 946684800  # 2000-01-01T00:00:00Z
_MAX_REASONABLE_EPOCH_SECONDS = 4102444800  # 2100-01-01T00:00:00Z


def is_ambiguous_short_date(value: Any) -> bool:
    """
    Return True for platform-specific short dates such as "1-30" or "04/12".

    These strings are common on TikTok and similar platforms, but without a year
    and locale they are ambiguous. Platform parsers should preserve the original
    value in metadata["raw_timestamp"] instead of exposing it as normalized time.
    """
    text = clean_text(value)
    if not text:
        return False
    return _AMBIGUOUS_SHORT_DATE_RE.fullmatch(text) is not None


def _normalize_epoch_timestamp(value: int | float) -> str | None:
    """Normalize only plausible Unix timestamps; reject plain counters."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None

    # Browser/JSON payloads sometimes expose milliseconds. Plain like/reply
    # counts such as 1154 must not become 1970 timestamps.
    if number > 10_000_000_000:
        number = number / 1000.0

    if not (_MIN_REASONABLE_EPOCH_SECONDS <= number <= _MAX_REASONABLE_EPOCH_SECONDS):
        return None

    return datetime.fromtimestamp(number, tz=timezone.utc).isoformat().replace("+00:00", "Z")


# ═══════════════════════════════════════════════════════════════════════════════
# 文本处理
# ═══════════════════════════════════════════════════════════════════════════════

def clean_text(text: Any) -> str:
    """去除多余空白，返回干净的单行文本。"""
    if text is None:
        return ""
    return re.sub(r"\s+", " ", str(text)).strip()


def looks_like_noise_text(text: str) -> bool:
    from ..config.scraper_models import NOISE_TEXT_PATTERNS

    lowered = clean_text(text).lower()
    if not lowered:
        return True
    if any(noise in lowered for noise in NOISE_TEXT_PATTERNS):
        return True
    if re.search(r"@font-face|font-family\s*:|src\s*:\s*url\(", lowered):
        return True
    if lowered.count("{") >= 1 and lowered.count("}") >= 1 and lowered.count(":") >= 2:
        return True
    if lowered.count("url(") >= 1 and lowered.count("/") >= 3:
        return True
    return False


def classify_comment_like_text(text: str) -> tuple[bool, str]:
    """判断文本是否像真实评论，并返回过滤原因，便于 debug。"""
    if text is None:
        return False, "text_is_none"

    lowered = clean_text(text).lower().strip()
    if not lowered:
        return False, "empty_after_clean"

    if len(lowered) < 8:
        return False, f"too_short(len={len(lowered)})"

    if looks_like_noise_text(lowered):
        return False, "noise_text"

    if re.fullmatch(r"\d+\s+comments?", lowered):
        return False, "pure_comment_counter"

    if len(lowered.split()) < 2 and len(lowered) < 18:
        return False, f"too_few_words(words={len(lowered.split())},len={len(lowered)})"

    return True, "ok"


def looks_like_comment(text: str) -> bool:
    """判断文本是否像一条真实评论（过滤噪声）。"""
    ok, _reason = classify_comment_like_text(text)
    return ok


def parse_compact_number(value: Any) -> int | None:
    """解析紧凑数字格式：'1.2K' → 1200, '3M' → 3000000, '1.2万' → 12000。"""
    if value in (None, ""):
        return None

    raw = clean_text(value).lower().replace(",", "").replace("，", "")
    if not raw:
        return None

    # Prefer a number immediately followed by a compact unit. This avoids
    # accidentally merging unrelated numbers from labels such as dates.
    match = re.search(r"(\d+(?:\.\d+)?)\s*([kmbw万億亿])?", raw)
    if not match:
        return None

    number_text = match.group(1)
    suffix = match.group(2) or ""
    multiplier = {
        "": 1,
        "k": 1_000,
        "m": 1_000_000,
        "b": 1_000_000_000,
        "w": 10_000,
        "万": 10_000,
        "億": 100_000_000,
        "亿": 100_000_000,
    }.get(suffix, 1)

    try:
        return int(float(number_text) * multiplier)
    except ValueError:
        return None


def coerce_int(value: Any) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def coerce_number(value: Any) -> int | float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0
    return int(number) if number.is_integer() else round(number, 4)


def normalize_timestamp(value: Any) -> str | None:
    """
    将各种时间格式标准化为 ISO 8601 字符串。

    Important behavior:
    - Relative timestamps like "3d" / "2 hours ago" are converted to ISO.
    - Plausible Unix epoch values are converted to ISO.
    - Ambiguous short dates like "1-30" are rejected as None. Platform parsers
      should keep the original text in metadata["raw_timestamp"].
    - English prose dates like "October 5, 2024" or "30 March 2024" are
      converted to ISO via dateutil when available (the Amazon-reviews path
      strips "Reviewed in COUNTRY on " and feeds the remainder here).
    - Unparseable free-form strings are preserved for backward compatibility.
    """
    if value in (None, ""):
        return None

    if isinstance(value, (int, float)):
        return _normalize_epoch_timestamp(value)

    text = clean_text(value)
    if not text:
        return None

    if is_ambiguous_short_date(text):
        return None

    if re.fullmatch(r"\d+(\.\d+)?", text):
        return _normalize_epoch_timestamp(float(text))

    relative = _normalize_relative_timestamp(text)
    if relative:
        return relative

    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    except ValueError:
        pass

    # Fallback: English prose dates such as "October 5, 2024", "30 March 2024",
    # "Oct 5 2024". This is gated by `_looks_like_prose_date` to avoid dateutil
    # silently parsing free-form text that happens to contain a number (e.g.
    # "Top 10" -> "0010-…"). The contract here is the same as the
    # ISO-fromisoformat branch: success returns ISO-Z; failure falls through to
    # preserving the raw text so platform parsers can still surface it via
    # metadata["raw_timestamp"].
    iso = _try_parse_prose_date(text)
    if iso:
        return iso

    return text


_PROSE_MONTH_RE = re.compile(
    r"\b("
    r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?"
    r")\b",
    re.IGNORECASE,
)


def _looks_like_prose_date(text: str) -> bool:
    """Heuristic gate for the dateutil fallback.

    Require both an English month name and a 4-digit year somewhere in the
    string. This rejects free text that happens to contain a number (e.g.
    "Top 10 picks") but accepts every observed Amazon-style format:
        "October 5, 2024"
        "30 March 2024"
        "Oct 5 2024"
        "5 Oct, 2024"
    """
    if not _PROSE_MONTH_RE.search(text):
        return False
    if not re.search(r"\b(19|20|21)\d{2}\b", text):
        return False
    return True


_PROSE_DATE_PREFIX_RE = re.compile(
    r"^(?:reviewed(?:\s+in\s+[^,]+?)?\s+on|posted(?:\s+on)?|published(?:\s+on)?|date|published)\s*[:\-]?\s+",
    re.IGNORECASE,
)


def _try_parse_prose_date(text: str) -> str | None:
    """Convert English prose dates to ISO via dateutil.

    Strategy:
      1. Strict pass: dateutil.parse(fuzzy=False) on the raw text. Catches
         clean inputs like "October 5, 2024" or "30 March 2024".
      2. Strip-and-retry: peel off common review-site prefixes (e.g.
         "Reviewed in the United States on …", "Posted on …") and re-parse
         strictly. Catches the deep-Amazon path where the scraper hasn't
         already stripped the country prefix.

    The `_looks_like_prose_date` gate runs against the original (un-stripped)
    text, so we never invoke dateutil on text that lacks both an English
    month and a 4-digit year. fuzzy=False is preserved throughout to avoid
    absorbing surrounding free-form text.
    """
    if _dateutil_parser is None:
        return None
    if not _looks_like_prose_date(text):
        return None

    candidates = [text]
    stripped = _PROSE_DATE_PREFIX_RE.sub("", text).strip()
    if stripped and stripped != text:
        candidates.append(stripped)

    for cand in candidates:
        try:
            parsed = _dateutil_parser.parse(cand, fuzzy=False)
        except (ValueError, TypeError, OverflowError):
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return None


def _normalize_relative_timestamp(text: str) -> str | None:
    lowered = clean_text(text).lower()
    if not lowered:
        return None

    # Strip common decorations that wrap real relative timestamps but break
    # strict fullmatch:
    #   "6 years ago (edited)"   -> "6 years ago"
    #   "edited 3 hours ago"     -> "3 hours ago"
    #   "Posted 2 days ago"      -> "2 days ago"
    #   "6 years ago · edited"   -> "6 years ago"
    #   "6 years ago, edited"    -> "6 years ago"
    lowered = re.sub(r"\s*\(\s*edited\s*\)\s*$", "", lowered)
    lowered = re.sub(r"\s*[·•,\-]\s*edited\s*$", "", lowered)
    lowered = re.sub(r"^(edited|posted|commented|published|updated)\s+", "", lowered)
    lowered = lowered.strip()

    now = datetime.now().astimezone()

    if lowered in {"just now", "moments ago", "today", "now"}:
        return now.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    if lowered == "yesterday":
        return (now - timedelta(days=1)).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

    match = re.fullmatch(
        r"(a|an|\d+)\s+(second|minute|hour|day|week|month|year)s?\s+ago",
        lowered,
    )

    compact_match = None
    if not match:
        # TikTok/X/Bilibili-like compact timestamps: 5m, 2h, 3d, 1w, 4mo, 1y.
        compact_match = re.fullmatch(r"(\d+)\s*(s|sec|m|min|h|d|w|mo|mon|y|yr)s?(?:\s+ago)?", lowered)
        if not compact_match:
            return None

    if match:
        quantity_raw, unit = match.groups()
        quantity = 1 if quantity_raw in {"a", "an"} else int(quantity_raw)
    else:
        assert compact_match is not None
        quantity = int(compact_match.group(1))
        unit_token = compact_match.group(2)
        unit = {
            "s": "second",
            "sec": "second",
            "m": "minute",
            "min": "minute",
            "h": "hour",
            "d": "day",
            "w": "week",
            "mo": "month",
            "mon": "month",
            "y": "year",
            "yr": "year",
        }.get(unit_token, unit_token)

    if unit == "second":
        delta = timedelta(seconds=quantity)
    elif unit == "minute":
        delta = timedelta(minutes=quantity)
    elif unit == "hour":
        delta = timedelta(hours=quantity)
    elif unit == "day":
        delta = timedelta(days=quantity)
    elif unit == "week":
        delta = timedelta(weeks=quantity)
    elif unit == "month":
        delta = timedelta(days=30 * quantity)
    elif unit == "year":
        delta = timedelta(days=365 * quantity)
    else:
        return None

    return (now - delta).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


# ═══════════════════════════════════════════════════════════════════════════════
# 平台识别 & 网络请求
# ═══════════════════════════════════════════════════════════════════════════════

def detect_platform(page_url: str) -> str:
    """根据 URL 自动识别平台。"""
    parsed = urlparse(page_url or "")
    netloc = parsed.netloc.lower()
    path = (parsed.path or "").lower()
    query = (parsed.query or "").lower()

    if "reddit.com" in netloc:
        return "Reddit"
    if "youtube.com" in netloc or "youtu.be" in netloc:
        return "YouTube"
    if "x.com" in netloc or "twitter.com" in netloc:
        return "X"
    if "tiktok.com" in netloc or "tiktokv.com" in netloc:
        return "TikTok"
    if "linkedin.com" in netloc:
        return "LinkedIn"
    if "bilibili.com" in netloc or "b23.tv" in netloc:
        return "Bilibili"
    if (
        "maps.google." in netloc
        or ("google." in netloc and path.startswith("/maps"))
        or ("google." in netloc and any(marker in query for marker in ("ludocid=", "cid=", "lrd=")))
    ):
        return "GoogleReviews"
    if "amazon." in netloc or "amzn.to" in netloc:
        return "AmazonReviews"
    if "bestbuy.com" in netloc:
        return "BestBuy"
    if "booking.com" in netloc:
        return "BookingReviews"
    if "facebook.com" in netloc:
        return "FacebookComments"
    if "instagram.com" in netloc:
        return "InstagramComments"
    if "agoda.com" in netloc:
        return "AgodaReviews"
    return "Generic"


def fetch_html(page_url: str, timeout: int = 20) -> str:
    """简单 GET 请求获取页面 HTML。"""
    response = requests.get(page_url, headers=DEFAULT_HEADERS, timeout=timeout)
    response.raise_for_status()
    response.encoding = response.encoding or response.apparent_encoding or "utf-8"
    return response.text


def extract_page_title(html: str) -> str | None:
    soup = BeautifulSoup(html, "html.parser")
    tag = soup.find("title")
    if not tag:
        return None
    title = clean_text(tag.get_text(" ", strip=True))
    return title or None


# ═══════════════════════════════════════════════════════════════════════════════
# YouTube JSON 解析工具
# ═══════════════════════════════════════════════════════════════════════════════

def extract_runs_text(value: Any) -> str:
    """从 YouTube JSON 的 runs 结构中提取文本。"""
    if isinstance(value, dict):
        if "simpleText" in value:
            return str(value.get("simpleText", ""))
        runs = value.get("runs", [])
        return "".join(str(item.get("text", "")) for item in runs if isinstance(item, dict))
    return ""


def extract_vote_count(renderer: dict[str, Any]) -> int:
    candidates = [
        renderer.get("voteCount", {}).get("simpleText"),
        renderer.get("voteCount", {}).get("accessibility", {}).get("accessibilityData", {}).get("label"),
        renderer.get("likeCount"),
    ]
    for candidate in candidates:
        value = parse_compact_number(candidate)
        if value is not None:
            return value
    return 0


def extract_youtube_replies_count(renderer: dict[str, Any]) -> int:
    candidates = [
        extract_runs_text(renderer.get("replyCount")),
        extract_runs_text(renderer.get("moreText")),
    ]
    for candidate in candidates:
        value = parse_compact_number(candidate)
        if value is not None:
            return value
    return 0


def extract_youtube_replies_count_from_text(text: Any) -> int:
    """从 'View 5 replies' 之类的按钮文本中提取回复数。"""
    if text in (None, ""):
        return 0
    cleaned = clean_text(text).lower().replace(",", "")
    match = re.search(r"(\d+(?:\.\d+)?)\s*([kmb])?", cleaned)
    if not match:
        return 0
    number_text = match.group(1)
    suffix = match.group(2)
    multiplier = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000}.get(suffix, 1)
    try:
        return int(float(number_text) * multiplier)
    except ValueError:
        return 0


def count_reddit_replies(replies: Any) -> int:
    if not isinstance(replies, dict):
        return 0
    children = replies.get("data", {}).get("children", [])
    return sum(1 for child in children if child.get("kind") == "t1")


# ═══════════════════════════════════════════════════════════════════════════════
# 去重、排序、格式转换
# ═══════════════════════════════════════════════════════════════════════════════

def _normalize_source_id_for_dedupe(value: Any) -> str:
    """
    Normalize a source/comment id before using it as a strong dedupe key.

    Some DOM parsers accidentally read structural ids such as id="comment" or
    id="content". Treating those as real ids collapses many different comments
    into one item. Return "" for such unsafe ids so dedupe can fall back to
    author + text + timestamp.
    """
    source_id = clean_text(value).lower()
    if not source_id:
        return ""

    invalid_ids = {
        "none",
        "null",
        "undefined",
        "nan",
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
    if source_id in invalid_ids:
        return ""

    # Reject very short generic ids. Keep generated ids like thread-0/reply-0-1.
    if len(source_id) < 4 and not re.fullmatch(r"(?:thread|reply)-\d+(?:-\d+)?", source_id):
        return ""

    return source_id


def _metadata_source_id(metadata: dict[str, Any]) -> Any:
    """Return the best candidate id from common metadata fields."""
    return (
        metadata.get("source_comment_id")
        or metadata.get("comment_id")
        or metadata.get("commentId")
        or metadata.get("review_id")
        or metadata.get("reviewId")
        or metadata.get("id")
    )


class CommentDedupeAccumulator:
    """
    Stateful counterpart to `dedupe_comments`.

    Holds the four seen-key sets across multiple `add_many` calls so
    items already accepted in earlier batches are rejected without
    re-keying. Each call costs O(|new|), not O(|seen| + |new|), making
    this the right structure when comments accumulate in stages —
    e.g. deep mode's seed → specialized → priority → local → assist
    pipeline, which previously rebuilt all four sets on every merge.

    Semantics are identical to the one-shot `dedupe_comments`, which
    is now a thin wrapper over this class. Adjusting one means
    adjusting the other.
    """

    __slots__ = (
        "_seen_exact",
        "_seen_content",
        "_seen_long_text",
        "_seen_source_ids",
        "_items",
    )

    def __init__(self) -> None:
        self._seen_exact: set[str] = set()
        self._seen_content: set[str] = set()
        self._seen_long_text: set[str] = set()
        self._seen_source_ids: set[str] = set()
        self._items: list[CommentItem] = []

    def add(self, c: CommentItem | None) -> bool:
        """Append `c` if it is not a duplicate. Return True iff appended."""
        if c is None:
            return False

        metadata = c.metadata or {}
        platform_key = clean_text(metadata.get("platform") or "").lower()
        source_key_part = clean_text(metadata.get("source") or "").lower()
        source_url_key = clean_text(metadata.get("source_url") or metadata.get("sourceUrl") or "").lower()

        source_id = _normalize_source_id_for_dedupe(
            c.source_comment_id or _metadata_source_id(metadata)
        )

        author_key = clean_text(
            (c.user or {}).get("display_name")
            or metadata.get("author")
            or metadata.get("author_name")
            or ""
        ).lower()

        text_key = _normalize_comment_text_key(c.text, author_key)
        ts_key = clean_text(c.timestamp or "").lower()
        reply_key = "reply" if c.is_reply else "top"

        if not text_key:
            return False

        if source_id:
            strong_source_key = "|".join(
                part for part in (
                    platform_key,
                    source_key_part,
                    source_url_key,
                    source_id,
                    reply_key,
                ) if part
            )
            if strong_source_key in self._seen_source_ids:
                return False
            self._seen_source_ids.add(strong_source_key)

        exact_key = "|".join(
            part for part in (
                platform_key,
                source_key_part,
                source_id,
                author_key,
                text_key,
                ts_key,
                reply_key,
            ) if part
        )
        if exact_key in self._seen_exact:
            return False
        self._seen_exact.add(exact_key)

        # The same comment can arrive through several sources in deep mode
        # (frontend seed, local Playwright, Apify). Collapse those copies
        # even when their metadata["source"] values differ.
        if author_key:
            content_key = "|".join(
                part for part in (
                    platform_key,
                    source_url_key,
                    author_key,
                    text_key,
                    ts_key,
                    reply_key,
                ) if part
            )
            if content_key in self._seen_content:
                return False
            self._seen_content.add(content_key)

        # Conservative secondary dedupe for repeated long DOM blocks.
        # Do not apply it to short comments or comments with author/source ids.
        if not source_id and not author_key and len(text_key) >= 80:
            long_text_key = "|".join(
                part for part in (platform_key, source_key_part, text_key, ts_key, reply_key) if part
            )
            if long_text_key in self._seen_long_text:
                return False
            self._seen_long_text.add(long_text_key)

        self._items.append(c)
        return True

    def add_many(self, comments) -> None:
        for c in comments or []:
            self.add(c)

    @property
    def items(self) -> list[CommentItem]:
        return self._items

    def __len__(self) -> int:
        return len(self._items)


def dedupe_comments(comments: list[CommentItem]) -> list[CommentItem]:
    """
    Deduplicate comments using safe stable identity.

    Rules:
    1. Use source_comment_id only when it looks like a real comment/review id.
       Never trust generic DOM ids such as "comment" or "content".
    2. When id is unavailable/unsafe, fall back to platform + source + author +
       normalized text + timestamp + reply/top marker.
    3. Keep the conservative long-text-only dedupe for repeated DOM blocks, but
       do not apply it to short comments or comments with authors.

    Implemented as a thin wrapper around `CommentDedupeAccumulator` —
    use the accumulator directly when comments arrive in stages so each
    batch only pays for keying its own new items.
    """
    accumulator = CommentDedupeAccumulator()
    accumulator.add_many(comments)
    return accumulator.items


def _normalize_comment_text_key(text: str, author_key: str = "") -> str:
    normalized = clean_text(text).lower()
    if not normalized:
        return ""

    if author_key:
        author_pattern = re.escape(author_key)
        normalized = re.sub(rf"^{author_pattern}[\s:：,\-|\"'“”‘’]*", "", normalized).strip()

    normalized = re.sub(r"^[>\"'“”‘’\s]+", "", normalized)
    return normalized


def apply_rank(comments: list[CommentItem]) -> list[CommentItem]:
    """给评论列表编号。"""
    for i, c in enumerate(comments, start=1):
        c.rank = i
        c.comment_id = str(i)
    return comments


def to_simple_dict(item: CommentItem) -> dict:
    """将 CommentItem 转为简单字典，供 main.py 的 RawComment 对接。"""
    return {
        "text": item.text,
        "likes": item.likes or 0,
        "timestamp": item.timestamp,
        "author": item.user.get("display_name"),
        "is_reply": item.is_reply,
        "reply_depth": item.reply_depth,
        "parent_comment_id": item.parent_comment_id,
        "source_comment_id": item.source_comment_id,
        "metadata": item.metadata or {},
    }


def comment_to_dict(comment: CommentItem) -> dict[str, Any]:
    """将 CommentItem 转为完整字典（含 user 信息），用于 LLM payload。"""
    metadata = dict(comment.metadata)
    if comment.source_comment_id:
        metadata["source_comment_id"] = comment.source_comment_id
    if comment.parent_comment_id:
        metadata["parent_comment_id"] = comment.parent_comment_id
    return {
        "comment_id": comment.comment_id,
        "text": comment.text,
        "timestamp": comment.timestamp,
        "likes": comment.likes,
        "replies_count": comment.replies_count,
        "score": comment.score,
        "rank": comment.rank,
        "is_reply": comment.is_reply,
        "reply_depth": comment.reply_depth,
        "parent_comment_id": comment.parent_comment_id,
        "user": {
            "display_name": comment.user.get("display_name"),
            "account_age_days": comment.user.get("account_age_days"),
            "country": comment.user.get("country"),
        },
        "metadata": metadata,
    }


# ═══════════════════════════════════════════════════════════════════════════════
# LLM payload 构建（供 CLI 调用用）
# ═══════════════════════════════════════════════════════════════════════════════

def build_aggregate_signals(comments: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(comments)
    total_likes = sum(coerce_int(c.get("likes")) for c in comments)
    total_replies = sum(coerce_int(c.get("replies_count")) for c in comments)
    high = sum(1 for c in comments if is_high_engagement(c, DEFAULT_HIGH_ENGAGEMENT_THRESHOLDS))
    return {
        "total_comments": total,
        "total_likes": total_likes,
        "avg_likes_per_comment": round(total_likes / total, 2) if total else 0.0,
        "avg_replies_per_comment": round(total_replies / total, 2) if total else 0.0,
        "num_high_engagement_comments": high,
    }


def build_llm_comment_payload(
    comments: list[CommentItem],
    platform: str,
    content_title: str,
    content_category: str,
    language: str | None = None,
) -> dict[str, Any]:
    normalized = [comment_to_dict(c) for c in comments]
    payload = {
        "analysis_context": {
            "platform": platform,
            "content_title": content_title,
            "content_category": content_category,
        },
        "comments": normalized,
        "aggregate_signals": build_aggregate_signals(normalized),
    }
    if language:
        payload["analysis_context"]["language"] = language
    return payload


def is_high_engagement(comment: dict[str, Any], thresholds: dict[str, int]) -> bool:
    return (
        coerce_int(comment.get("likes")) >= thresholds["likes"]
        or coerce_int(comment.get("replies_count")) >= thresholds["replies_count"]
        or coerce_number(comment.get("score")) >= thresholds["score"]
    )


def default_content_category(platform: str) -> str:
    if platform == "YouTube":
        return "video comments"
    if platform == "TikTok":
        return "short-video comments"
    if platform == "LinkedIn":
        return "professional post comments"
    if platform == "Reddit":
        return "discussion thread"
    if platform == "GoogleReviews":
        return "business reviews"
    if platform == "AmazonReviews":
        return "product reviews"
    if platform == "BestBuy":
        return "product reviews"
    if platform == "BookingReviews":
        return "hotel reviews"
    if platform == "FacebookComments":
        return "social media comments"
    if platform == "InstagramComments":
        return "social media comments"
    if platform == "AgodaReviews":
        return "hotel reviews"
    return "online comments"
