"""Pre-LLM comment sanitiser.

Strips marketing copy, UI chrome ("Try it now", "Free during beta",
"Show original", ...) and other platform boilerplate from comment
dicts before they reach the LLM agents. The marker lists in
:data:`_MARKETING_MARKERS` are deliberately exhaustive — false
positives matter less here than letting a stale "Install now" CTA
through into the summary prompt as if it were a real comment.

Public entry point: :func:`sanitize_comment_dicts_for_llm`.
"""

from __future__ import annotations

import re
from typing import Any

from .scraper_utils import clean_text


_MARKETING_MARKERS = (
    "try it now",
    "free during beta",
    "beta access",
    "official online editor",
    "official editor",
    "full support for",
    "track your model",
    "track your",
    "easily create",
    "with various templates",
    "templates",
    "download now",
    "install now",
    "get started",
    "join now",
    "join beta",
    "launch your own",
    "available now",
    "official app",
    "official website",
    "sign up",
    "made with",
    "turn ideas into",
    "social media agent",
    "approve the ai posts",
    "publish and analyze posts",
)

_UI_MARKERS = (
    "translated from",
    "show original",
    "show translation",
    "translate post",
    "privacy policy",
    "terms of service",
    "cookie policy",
    "promoted",
    "sponsored",
)

_HANDLE_RE = re.compile(r"@\w{2,}")
_RELATIVE_TIME_RE = re.compile(r"(?:\s*)\b\d+\s*(?:s|m|h|d|w)\b", re.IGNORECASE)
_STATS_TAIL_RE = re.compile(r"(?:\s\d+(?:\.\d+)?[kmb]?){3,}\s*$", re.IGNORECASE)
_PROMO_DOMAIN_RE = re.compile(r"\b(?:from|via)\s+[a-z0-9-]+\.[a-z]{2,}\b", re.IGNORECASE)
_PRICE_RE = re.compile(r"\$\s?\d+(?:\.\d+)?\s*/\s*(?:mo|month)", re.IGNORECASE)
_TRAILING_UI_CTA_RE = re.compile(
    r"(?:\s+|[\s\"'“”‘’([{]+)(?:read more|show more|see more|show less)(?:[\s\"'“”‘’)\]}.,!?]*)$",
    re.IGNORECASE,
)
_CTA_RE = re.compile(
    r"\b(try it now|download|install|join|sign up|get started|learn more|check it out|available now)\b",
    re.IGNORECASE,
)
_FEATURE_RE = re.compile(
    r"\b(full support for|official .* editor|track your|easily create|with various templates|made with)\b",
    re.IGNORECASE,
)
_BILIBILI_TAIL_RE = re.compile(
    r"(?:\s*(?:20\d{2}[-/.]\d{1,2}[-/.]\d{1,2}\s+\d{1,2}:\d{2}).*)$"
)
_BILIBILI_REPLY_RE = re.compile(r"\s*(?:\u5171\d+\u6761\u56de\u590d.*)$")
_BILIBILI_UI_RE = re.compile(
    "(?:"
    "\\u590d\\u5236\\u94fe\\u63a5|"
    "\\u52a0\\u5165\\u9ed1\\u540d\\u5355|"
    "\\u4e3e\\u62a5|"
    "\\u56de\\u590d|"
    "\\u67e5\\u770b\\u56de\\u590d|"
    "\\u70b9\\u51fb\\u67e5\\u770b|"
    "\\u5171\\d+\\u6761\\u56de\\u590d|"
    "\\u5c55\\u5f00|"
    "\\u6536\\u8d77|"
    "\\u70b9\\u8d5e|"
    "\\u5206\\u4eab"
    ")"
)
_BILIBILI_PROFILE_RE = re.compile(
    r"(?:\bno\.?\s*\d{3,}\b|uid\s*[:\uff1a]?\s*\d{4,})",
    re.IGNORECASE,
)
_HOTEL_OWNER_RESPONSE_START_RE = re.compile(
    r"(?i)(?:^|[.!?。！？\"'“”‘’]\s*)"
    r"(?:hi|dear|hello)\s+[A-Z][A-Za-z .'\-]{1,40},?\s+"
    r"(?:(?:thank|thanks)\s+you|we\s+(?:appreciate|are\s+glad|look\s+forward)|"
    r"your\s+(?:feedback|comments?)\s+)",
)
_HOTEL_OWNER_RESPONSE_MARKER_RE = re.compile(
    r"(?i)\b(?:"
    r"thank you(?:\s+(?:so|very)\s+much)?\s+for\s+(?:your|the)\s+(?:kind\s+)?(?:words|feedback|review|comments?)|"
    r"we(?:'|’)?re delighted (?:to hear|that you|you|to know)|"
    r"we are delighted (?:to hear|that you|you|to know)|"
    r"we(?:'|’)?re thrilled (?:to hear|that you|you|to know)|"
    r"your feedback means a lot to us|"
    r"we truly appreciate your feedback|"
    r"we appreciate your feedback|"
    r"your comments help us identify areas for improvement|"
    r"we'?re committed to making your next stay|"
    r"(?:we\s+)?look forward to welcoming you(?:\s+back)?|"
    r"regards,\s*[^.]{0,80}\b(?:general manager|hotel manager|front office manager|management)|"
    r"(?:general manager|hotel manager|front office manager)\b"
    r")",
)


def _strip_author_prefix(text: str, author: str | None) -> str:
    cleaned = clean_text(text)
    author_clean = clean_text(author)
    if not cleaned or not author_clean:
        return cleaned

    author_patterns = {
        re.escape(author_clean),
        re.escape(author_clean.lstrip("@")),
    }

    for author_pattern in author_patterns:
        if not author_pattern:
            continue
        cleaned = re.sub(
            rf"^\s*@?{author_pattern}\s*(?:[:\-|\"']+|\bsaid\b\s*[:\-]?)?\s*",
            "",
            cleaned,
            flags=re.IGNORECASE,
        ).strip()

    return cleaned


def _strip_wrapping_quotes(text: str) -> str:
    cleaned = clean_text(text)
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in {'"', "'"}:
        return cleaned[1:-1].strip()
    return cleaned


def _strip_trailing_ui_cta(text: str) -> str:
    return clean_text(_TRAILING_UI_CTA_RE.sub("", clean_text(text)))


def _strip_bilibili_footer(text: str) -> str:
    cleaned = clean_text(text)
    if not cleaned:
        return cleaned

    cleaned = _BILIBILI_TAIL_RE.sub("", cleaned).strip()
    cleaned = _BILIBILI_REPLY_RE.sub("", cleaned).strip()

    while True:
        match = _BILIBILI_UI_RE.search(cleaned)
        if not match:
            break
        prefix = cleaned[:match.start()].rstrip(" ,.;:|/-")
        if len(prefix) >= 4:
            cleaned = prefix
            break
        cleaned = cleaned[:match.start()].strip()

    if (
        _BILIBILI_PROFILE_RE.search(cleaned)
        and not re.search(r"[\u4e00-\u9fff]", cleaned)
        and len(cleaned) <= 40
    ):
        return ""

    return cleaned


def _strip_hotel_owner_response(text: str) -> str:
    cleaned = clean_text(text)
    if not cleaned:
        return cleaned

    starts: list[int] = []
    for pattern in (_HOTEL_OWNER_RESPONSE_START_RE, _HOTEL_OWNER_RESPONSE_MARKER_RE):
        match = pattern.search(cleaned)
        if match:
            start = match.start()
            # If the response begins right after a closing quote/punctuation,
            # leave the guest review before that separator.
            while start > 0 and cleaned[start - 1].isspace():
                start -= 1
            starts.append(start)

    if not starts:
        return cleaned

    cut_at = min(starts)
    if cut_at <= 0:
        return ""

    return clean_text(cleaned[:cut_at].rstrip(" .,;:!?-|/\"'“”‘’"))


def looks_like_ad_or_ui_text(text: str) -> bool:
    t = clean_text(text)
    lowered = t.lower()
    if not lowered:
        return True

    if any(marker in lowered for marker in _UI_MARKERS):
        return True

    if _HOTEL_OWNER_RESPONSE_MARKER_RE.search(t) and len(t) <= 700:
        return True

    if any(marker in lowered for marker in _MARKETING_MARKERS):
        return True

    if _PRICE_RE.search(lowered):
        return True

    if _PROMO_DOMAIN_RE.search(lowered):
        return True

    if _CTA_RE.search(lowered) and _FEATURE_RE.search(lowered):
        return True

    if re.search(r"^hey[,! ]+[a-z0-9&/ \-]{3,40}[!:]", lowered):
        return True

    if _HANDLE_RE.search(t) and _RELATIVE_TIME_RE.search(lowered):
        return True

    if _STATS_TAIL_RE.search(lowered):
        return True

    if re.search(r"\bfrom\s+[a-z0-9-]+\.[a-z]{2,}\b", lowered):
        return True

    return False


def comment_quality_score(text: str) -> float:
    t = clean_text(text)
    lowered = t.lower()
    if not t:
        return 0.0

    score = 1.0

    if looks_like_ad_or_ui_text(t):
        score -= 0.9

    if len(t) < 12:
        score -= 0.3
    elif 30 <= len(t) <= 350:
        score += 0.15
    elif len(t) > 700:
        score -= 0.2

    if re.search(r"[.!?\u3002\uff01\uff1f]", t):
        score += 0.12
    if re.search(r"[, \u3001\u3002\uff0c]", t):
        score += 0.08

    if re.search(r"^(i|we|they|he|she|it|this|that|and then|honestly|personally)\b", lowered):
        score += 0.12

    return max(0.0, min(1.0, score))


def sanitize_comment_dicts_for_llm(
    comments: list[dict[str, Any]],
    *,
    keep_max: int | None = None,
    min_quality: float = 0.28,
    preserve_order: bool = False,
) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    seen: set[str] = set()

    for comment in comments:
        text = clean_text(comment.get("text", ""))
        text = _strip_author_prefix(text, comment.get("author"))
        text = _strip_trailing_ui_cta(text)
        text = _strip_bilibili_footer(text)
        text = _strip_hotel_owner_response(text)
        text = _strip_wrapping_quotes(text)
        if not text:
            continue

        key = text.lower()
        if key in seen:
            continue
        seen.add(key)

        if looks_like_ad_or_ui_text(text):
            continue

        quality = comment_quality_score(text)
        if quality < min_quality:
            continue

        new_comment = dict(comment)
        new_comment["text"] = text
        new_comment.setdefault("metadata", {})
        new_comment["metadata"] = dict(new_comment["metadata"])
        new_comment["metadata"]["quality_score"] = round(quality, 4)

        cleaned.append(new_comment)

    if not preserve_order:
        cleaned.sort(
            key=lambda c: (
                c.get("likes", 0),
                c.get("metadata", {}).get("quality_score", 0),
                len(c.get("text", "")),
            ),
            reverse=True,
        )

    if keep_max is not None:
        cleaned = cleaned[:keep_max]

    return cleaned
