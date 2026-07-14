"""
Facebook and Instagram DOM comment parsers.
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
    looks_like_noise_text,
    normalize_timestamp,
    parse_compact_number,
)

logger = logging.getLogger(__name__)


def _social_debug(stage: str, **fields):
    logger.info("[SCRAPER DEBUG][social_%s] %s", stage, fields)


FACEBOOK_COMMENT_CONTAINERS = (
    "div[aria-label*='Comment by' i]",
    "div[role='article'][aria-label*='comment' i]",
    "div[data-testid*='comment' i]",
    "[class*='comment' i][role='article']",
)

INSTAGRAM_COMMENT_CONTAINERS = (
    "ul ul li",
    "article ul li",
    "div[role='dialog'] ul li",
    "[data-testid*='comment' i]",
    "[class*='comment' i]",
)

SOCIAL_TEXT_SELECTORS = (
    "[dir='auto']",
    "span[lang]",
    "div[lang]",
    "span",
)

SOCIAL_AUTHOR_SELECTORS = (
    "a[role='link'] strong",
    "h3 a",
    "a[href*='/'] span",
    "strong",
)

SOCIAL_TIME_SELECTORS = (
    "time",
    "abbr",
    "a[href*='comment_id']",
)

SOCIAL_LIKE_SELECTORS = (
    "[aria-label*='like' i]",
    "[aria-label*='reaction' i]",
    "[class*='like' i]",
)

SOCIAL_UI_EXACT = {
    "like",
    "reply",
    "share",
    "send",
    "more",
    "see more",
    "view replies",
    "view previous comments",
    "write a comment",
    "add a comment",
    "log in",
    "sign up",
    "follow",
    "following",
    "liked by",
    "translation",
}

SOCIAL_UI_PREFIXES = (
    "view ",
    "see translation",
    "hide ",
    "most relevant",
    "all comments",
    "load more",
)

SOCIAL_COMPACT_TIME_RE = re.compile(
    r"^(?:now|just now|\d+\s*(?:s|sec|m|min|h|d|w|mo|mon|y|yr)s?|\d+\s+(?:seconds?|minutes?|hours?|days?|weeks?|months?|years?)\s+ago)$",
    re.IGNORECASE,
)

# Strip a trailing Facebook/Instagram-style UI footer only when the tail has
# an unambiguous UI shape: a numeric likes count, a "view (all N) replies/
# comments" link, or a bare "view replies" link. The previous version of this
# regex used a bare alternation `(?:reply|like|...|send|share)` with the
# IGNORECASE flag and `.*$`, which silently truncated long comments at the
# first occurrence of any of those words inside the body
# (e.g. "how the brain can act like an overactive smoke detector...").
SOCIAL_TRAILING_UI_RE = re.compile(
    r"\s+(?:\d[\d,]*(?:\.\d+)?\s*[kmb]?\s+likes?\b"
    r"|view\s+all\s+\d[\d,]*(?:\.\d+)?\s*[kmb]?\s+(?:replies|comments)\b"
    r"|view\s+replies?\b)[\s\S]*$",
    re.IGNORECASE,
)


def scrape_facebook_comments(
    html: str,
    page_url: str | None = None,
    max_comments: int = 100,
) -> list[CommentItem]:
    return _scrape_social_comments(
        html=html,
        page_url=page_url,
        max_comments=max_comments,
        platform="FacebookComments",
        container_selectors=FACEBOOK_COMMENT_CONTAINERS,
    )


def scrape_instagram_comments(
    html: str,
    page_url: str | None = None,
    max_comments: int = 100,
) -> list[CommentItem]:
    return _scrape_social_comments(
        html=html,
        page_url=page_url,
        max_comments=max_comments,
        platform="InstagramComments",
        container_selectors=INSTAGRAM_COMMENT_CONTAINERS,
    )


def _scrape_social_comments(
    *,
    html: str,
    page_url: str | None,
    max_comments: int,
    platform: str,
    container_selectors: tuple[str, ...],
) -> list[CommentItem]:
    if not html or max_comments <= 0:
        return []

    soup = BeautifulSoup(html, "html.parser")
    comments: list[CommentItem] = []
    seen: set[str] = set()
    containers = _collect_containers(soup, container_selectors, platform=platform)

    for element, selector in containers:
        if len(comments) >= max_comments:
            break

        author = _extract_author(element)
        timestamp_raw = _extract_timestamp(element)
        text = _extract_comment_text(element, author=author, timestamp_raw=timestamp_raw)
        if not _looks_like_social_comment_text(text):
            continue

        likes = _extract_likes(element)
        source_id = _extract_comment_id(element)
        key = "|".join(
            part
            for part in (
                source_id or "",
                clean_text(author).lower(),
                clean_text(text).lower(),
                clean_text(timestamp_raw).lower(),
            )
            if part
        )
        if key in seen:
            continue
        seen.add(key)

        comments.append(
            CommentItem(
                source_comment_id=source_id,
                text=text,
                timestamp=normalize_timestamp(timestamp_raw) if timestamp_raw else None,
                likes=likes,
                score=likes,
                is_reply=True,
                reply_depth=1,
                user={"display_name": author, "account_age_days": None, "country": None},
                metadata={
                    "platform": platform,
                    "source": "dom",
                    "selector": selector,
                    "source_url": page_url,
                },
            )
        )

    ranked = apply_rank(dedupe_comments(comments)[:max_comments])
    _social_debug(
        "extraction",
        platform=platform,
        candidate_count=len(containers),
        parsed_count=len(ranked),
        sample=[item.text[:120] for item in ranked[:3]],
    )
    return ranked


def _collect_containers(
    soup: BeautifulSoup,
    selectors: tuple[str, ...],
    *,
    platform: str,
) -> list[tuple[Tag, str]]:
    items: list[tuple[Tag, str]] = []
    seen: set[int] = set()
    roots = _select_social_search_roots(soup, selectors=selectors, platform=platform)

    for root in roots:
        for selector in selectors:
            for node in root.select(selector):
                if not isinstance(node, Tag):
                    continue
                if id(node) in seen:
                    continue
                if _is_hidden_social_node(node):
                    continue
                text = clean_text(node.get_text(" ", strip=True))
                if len(text) < 3 or len(text) > 2200:
                    continue
                seen.add(id(node))
                items.append((node, selector))
    return items


def _select_social_search_roots(
    soup: BeautifulSoup,
    *,
    selectors: tuple[str, ...],
    platform: str,
) -> list[Tag]:
    if platform == "FacebookComments":
        candidate_roots = soup.select(
            "[role='dialog'][aria-modal='true'], "
            "[role='dialog']:not([aria-hidden='true']), "
            "[role='main']:not([aria-hidden='true'])"
        )
    elif platform == "InstagramComments":
        candidate_roots = soup.select(
            "[role='dialog'][aria-modal='true'], "
            "article:not([aria-hidden='true']), "
            "main:not([aria-hidden='true'])"
        )
    else:
        candidate_roots = []

    roots: list[Tag] = []
    seen: set[int] = set()
    for root in candidate_roots:
        if not isinstance(root, Tag):
            continue
        if id(root) in seen or _is_hidden_social_node(root):
            continue
        if not any(root.select_one(selector) for selector in selectors):
            continue
        seen.add(id(root))
        roots.append(root)

    # Prefer scoped active roots when available. Facebook keeps old route
    # content in the SPA DOM, and scanning the full document can mix hidden
    # comments from a previous post into the current post.
    return roots or [soup]


def _is_hidden_social_node(node: Tag) -> bool:
    for current in [node, *node.parents]:
        if not isinstance(current, Tag):
            continue
        if current.has_attr("hidden") or current.has_attr("inert"):
            return True
        aria_hidden = clean_text(current.get("aria-hidden") or "").lower()
        if aria_hidden == "true":
            return True
        style = clean_text(current.get("style") or "").replace(" ", "").lower()
        if any(marker in style for marker in ("display:none", "visibility:hidden")):
            return True
        if "opacity:0" in style and "pointer-events:none" in style:
            return True
    return False


def _extract_author(element: Tag) -> str | None:
    for selector in SOCIAL_AUTHOR_SELECTORS:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            text = clean_text(node.get_text(" ", strip=True))
            if _looks_like_author(text):
                return text
    return None


def _extract_timestamp(element: Tag) -> str | None:
    for selector in SOCIAL_TIME_SELECTORS:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            text = clean_text(
                node.get("datetime")
                or node.get("title")
                or node.get("aria-label")
                or node.get_text(" ", strip=True)
            )
            if text and _looks_like_social_timestamp(text):
                return text
    return None


def _extract_comment_text(element: Tag, *, author: str | None, timestamp_raw: str | None) -> str:
    excluded = {clean_text(author).lower(), clean_text(timestamp_raw).lower()}
    candidates: list[str] = []
    seen: set[str] = set()

    for selector in SOCIAL_TEXT_SELECTORS:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            if _is_inside_action_or_nested(node, element):
                continue
            text = _sanitize_social_comment_text(
                _extract_clean_text(node),
                author=author,
                timestamp_raw=timestamp_raw,
            )
            lowered = text.lower()
            if not text or lowered in seen or lowered in excluded:
                continue
            if not _looks_like_social_comment_text(text):
                continue
            seen.add(lowered)
            candidates.append(text)

    if candidates:
        return max(candidates, key=_score_text_candidate)

    text = _extract_clean_text(element)
    parts = [part for part in re.split(r"\s{2,}|\s+\b(?:Like|Reply|Share)\b\s*", text) if part]
    parts = [
        cleaned
        for part in parts
        if (
            cleaned := _sanitize_social_comment_text(
                part,
                author=author,
                timestamp_raw=timestamp_raw,
            )
        )
        and _looks_like_social_comment_text(cleaned)
        and cleaned.lower() not in excluded
    ]
    return max(parts, key=_score_text_candidate) if parts else ""


def _extract_clean_text(node: Tag) -> str:
    fragment = BeautifulSoup(str(node), "html.parser")
    for noisy in fragment.select("script, style, svg, button, input, textarea, select, [aria-hidden='true']"):
        noisy.decompose()
    return clean_text(fragment.get_text(" ", strip=True))


def _is_inside_action_or_nested(node: Tag, root: Tag) -> bool:
    for parent in [node, *node.parents]:
        if not isinstance(parent, Tag):
            continue
        if parent is root:
            return False
        role = (parent.get("role") or "").lower()
        aria = clean_text(parent.get("aria-label") or "").lower()
        if role == "button" or any(token in aria for token in ("like", "reply", "share", "more")):
            return True
    return False


def _looks_like_author(text: str | None) -> bool:
    cleaned = clean_text(text)
    if not cleaned or len(cleaned) > 80:
        return False
    lowered = cleaned.lower()
    if _looks_like_social_ui(cleaned):
        return False
    if re.fullmatch(r"@\w+", cleaned):
        return True
    return any(char.isalpha() for char in cleaned) and len(cleaned.split()) <= 6 and lowered not in SOCIAL_UI_EXACT


def _looks_like_social_comment_text(text: str | None) -> bool:
    cleaned = clean_text(text)
    if not cleaned:
        return False
    if _looks_like_social_ui(cleaned) or looks_like_noise_text(cleaned):
        return False
    if looks_like_comment(cleaned):
        return True
    if len(cleaned) >= 2 and re.search(r"[A-Za-z0-9\u4e00-\u9fff]", cleaned):
        return not re.fullmatch(r"@\w+|\d+[smhdwy]", cleaned.lower())
    return False


def _looks_like_social_timestamp(text: str | None) -> bool:
    cleaned = clean_text(text or "")
    if not cleaned:
        return False
    lowered = cleaned.lower()
    if SOCIAL_COMPACT_TIME_RE.fullmatch(lowered):
        return True
    if re.search(r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b", lowered):
        return True
    if re.search(r"\b\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?\b", lowered):
        return True
    if re.search(r"\b\d{4}-\d{1,2}-\d{1,2}\b", lowered):
        return True
    return False


def _looks_like_social_username_prefix(value: str, remainder: str, original: str) -> bool:
    token = clean_text(value)
    if not token or token.lower() in SOCIAL_UI_EXACT:
        return False
    if token[0].isupper():
        return False
    if not re.fullmatch(r"[A-Za-z0-9._]{2,30}", token):
        return False

    lowered_original = clean_text(original).lower()
    has_profile_marker = re.match(
        rf"^{re.escape(token.lower())}\s+(?:verified\s+)?(?:\d+\s*)?(?:s|m|h|d|w|mo|y)\b",
        lowered_original,
    )
    has_username_shape = any(char in token for char in "._") or any(char.isdigit() for char in token)
    return bool(has_profile_marker or has_username_shape)


def _sanitize_social_comment_text(
    text: str,
    *,
    author: str | None,
    timestamp_raw: str | None,
) -> str:
    cleaned = clean_text(text)
    if not cleaned:
        return ""

    cleaned = SOCIAL_TRAILING_UI_RE.sub("", cleaned).strip()
    cleaned = re.sub(r"\s+(?:read more|show more|see more)$", "", cleaned, flags=re.IGNORECASE).strip()

    author_text = clean_text(author)
    if author_text:
        author_pattern = re.escape(author_text)
        cleaned = re.sub(
            rf"^@?{author_pattern}\s+(?:verified\s+)?",
            "",
            cleaned,
            flags=re.IGNORECASE,
        ).strip()

    timestamp_text = clean_text(timestamp_raw)
    if timestamp_text:
        cleaned = re.sub(rf"^{re.escape(timestamp_text)}\s+", "", cleaned, flags=re.IGNORECASE).strip()

    # Instagram commonly flattens a comment card as:
    # "username Verified 35w actual comment 255 likes Reply Like View all ..."
    # When the author selector missed the username, infer that first compact token
    # as metadata and keep the actual comment body.
    inferred = re.match(
        r"^([A-Za-z0-9._]{2,30})\s+(?:verified\s+)?(?:(?:\d+\s*)?(?:s|m|h|d|w|mo|y)\s+)?(.+)$",
        cleaned,
        flags=re.IGNORECASE,
    )
    if inferred:
        possible_author = inferred.group(1)
        remainder = clean_text(inferred.group(2))
        if (
            _looks_like_social_username_prefix(possible_author, remainder, cleaned)
            and _looks_like_social_comment_text(remainder)
            and not SOCIAL_COMPACT_TIME_RE.fullmatch(remainder)
        ):
            cleaned = remainder

    cleaned = re.sub(
        r"^(?:verified\s+)?(?:\d+\s*)?(?:s|sec|m|min|h|d|w|mo|mon|y|yr)s?\s+",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()
    cleaned = SOCIAL_TRAILING_UI_RE.sub("", cleaned).strip()

    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in {"\"", "'"}:
        cleaned = cleaned[1:-1].strip()

    return clean_text(cleaned)


def _looks_like_social_ui(text: str) -> bool:
    lowered = clean_text(text).lower()
    if not lowered:
        return True
    if SOCIAL_COMPACT_TIME_RE.fullmatch(lowered):
        return True
    if lowered in SOCIAL_UI_EXACT:
        return True
    if any(lowered.startswith(prefix) for prefix in SOCIAL_UI_PREFIXES):
        return True
    if re.fullmatch(r"\d+\s*(?:likes?|replies|comments?)", lowered):
        return True
    return False


def _score_text_candidate(text: str) -> tuple[int, int, int]:
    cleaned = clean_text(text)
    return (
        1 if re.search(r"[A-Za-z\u4e00-\u9fff]", cleaned) else 0,
        1 if re.search(r"[.!?\u3002\uff01\uff1f]", cleaned) else 0,
        len(cleaned),
    )


def _extract_likes(element: Tag) -> int:
    best = 0
    for selector in SOCIAL_LIKE_SELECTORS:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            text = clean_text(node.get("aria-label") or node.get_text(" ", strip=True))
            if not any(marker in text.lower() for marker in ("like", "reaction")):
                continue
            parsed = parse_compact_number(text)
            if parsed is not None:
                best = max(best, parsed)

    if best <= 0:
        text_blob = clean_text(element.get_text(" ", strip=True))
        match = re.search(r"\b(\d[\d,]*(?:\.\d+)?\s*[kmb]?)\s+likes?\b", text_blob, flags=re.IGNORECASE)
        if match:
            parsed = parse_compact_number(match.group(1))
            if parsed is not None:
                best = max(best, parsed)
    return best


def _extract_comment_id(element: Tag) -> str | None:
    for attr in ("data-commentid", "data-comment-id", "data-ft", "id"):
        value = clean_text(element.get(attr) or "")
        if value:
            return value
    for node in element.select("a[href*='comment_id'], a[href*='comment_id=']"):
        href = clean_text(node.get("href") or "")
        match = re.search(r"comment_id[=/](\d+)|comment_id=(\d+)", href)
        if match:
            return match.group(1) or match.group(2)
    return None
