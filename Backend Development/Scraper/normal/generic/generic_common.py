"""Shared helpers for the generic-platform fallback parser.

Used by ``generic_selector``, ``generic_template`` and
``generic_structured`` when the page does not match any of the
platform-specific parsers under ``Scraper/normal/platforms/``. The
helpers focus on three tasks:

* Recognising comment / review nodes in arbitrary DOMs (selector
  scoring, attribute-bag matching, body-text reconciliation).
* Filtering out noise that masquerades as comments — navigation
  links, marketing copy, aggregated thread previews, profile cards,
  translated-from labels and other platform UI chrome.
* Extracting the three core fields the downstream pipeline expects:
  comment body, author, timestamp.

Pure functions, no I/O — every helper takes already-parsed
BeautifulSoup nodes or plain strings as input.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from bs4 import BeautifulSoup, Tag

from ...config.scraper_models import GENERIC_COMMENT_SELECTORS
from ...utils.scraper_utils import (
    clean_text,
    looks_like_comment,
    looks_like_noise_text,
    normalize_timestamp,
)


logger = logging.getLogger(__name__)

EXTRA_NOISE_MARKERS = (
    # Translation / platform UI
    "translated from",
    "show original",
    "show translation",
    "translate post",
    "see translation",
    "show more",
    "show more replies",
    "load more",
    "view more",
    "read more",
    "post your reply",
    "write a reply",
    "add a comment",
    "sort by",
    "copy link",
    "report",
    "share",
    "view analytics",

    # Ads / promotions / account gates
    "promoted",
    "sponsored",
    "advertisement",
    "sign up today",
    "sign in to",
    "log in to",
    "join now",
    "cancel anytime",
    "ad new!",
    "create, publish and analyze",
    "publish and analyze posts",
    "social media agent",
    "approve the ai posts",
    "download the app",
    "open app",

    # Legal / page chrome
    "privacy policy",
    "terms of service",
    "cookie policy",
    "cookie settings",
    "all rights reserved",

    # Social profile/action bundles
    "reaction button state",
    "premium profile",
    "open to work",
    "community top voice",
    "top voice",
)

GENERIC_UI_OVERLAY_RE = re.compile(
    r"modal|dialog|drawer|popover|overlay|sheet|lightbox|tooltip|menu|navigation|nav\b",
    re.IGNORECASE,
)

GENERIC_REVIEW_ROOT_SELECTORS = (
    "[itemtype*='Review' i]",
    "[itemtype*='Comment' i]",
    "[itemprop='review']",
    "[data-review-id]",
    "[data-bv-review-id]",
    "[data-bv-show]",
    "[class*='bv-' i]",
    "[id*='bv-' i]",
    "[data-testid*='review' i]",
    "[data-testid*='comment' i]",
    "[class*='review' i]",
    "[class*='reviews' i]",
    "[class*='comments' i]",
    "[class*='replies' i]",
    "[id*='review' i]",
    "[id*='reviews' i]",
    "[id*='comments' i]",
)

GENERIC_GROUP_ROOT_SELECTORS = (
    "[role='feed']",
    "[role='list']",
    "[data-testid*='reviews' i]",
    "[data-testid*='comments' i]",
    "[class*='review-list' i]",
    "[class*='reviews-list' i]",
    "[class*='comment-list' i]",
    "[class*='comments-list' i]",
    "[class*='comment-feed' i]",
    "[class*='discussion' i]",
    "[class*='thread' i]",
    "[class*='replies' i]",
    "[id*='reviews' i]",
    "[id*='comments' i]",
)

GENERIC_AUTHOR_SELECTORS = (
    "[itemprop='author']",
    "[class*='author' i]",
    "[class*='user' i]",
    "[class*='profile' i]",
    "[data-testid*='author' i]",
    "[data-testid*='user' i]",
)

GENERIC_TIME_SELECTORS = (
    "time",
    "[itemprop='datePublished']",
    "[itemprop='dateCreated']",
    "[class*='date' i]",
    "[class*='time' i]",
    "[class*='timestamp' i]",
    "[data-testid*='time' i]",
)

GENERIC_BODY_SELECTORS = (
    "[itemprop='reviewBody']",
    "[itemprop='text']",
    "[data-testid*='commentText' i]",
    "[data-testid*='comment-text' i]",
    "[data-testid*='reviewText' i]",
    "[data-testid*='review-text' i]",
    "[data-testid*='body' i]",
    "[data-testid*='content' i]",
    "[class*='comment-text' i]",
    "[class*='comment-body' i]",
    "[class*='comment-content' i]",
    "[class*='review-text' i]",
    "[class*='review-body' i]",
    "[class*='review-content' i]",
    "[class*='reply-text' i]",
    "[class*='reply-body' i]",
    "[class*='commentary' i]",
    "[class*='message' i]",
    "[class*='text-view' i]",
    "[class*='content' i]",
    "[class*='body' i]",
    "[class*='text' i]",
    "blockquote",
    "p",
)

TEXT_TAGS = frozenset({"p", "span", "div", "td", "li", "article", "section", "blockquote"})


GENERIC_NOISY_DESCENDANT_SELECTORS = (
    "script",
    "style",
    "noscript",
    "template",
    "svg",
    "img",
    "picture",
    "video",
    "source",
    "iframe",
    "button",
    "input",
    "textarea",
    "select",
    "[aria-hidden='true']",
    "[hidden]",
    "[role='button']",
    "[role='menu']",
    "[role='navigation']",
    "[role='dialog']",
    "[class*='avatar' i]",
    "[class*='profile' i]",
    "[class*='author' i]",
    "[class*='user-name' i]",
    "[class*='username' i]",
    "[class*='toolbar' i]",
    "[class*='action' i]",
    "[class*='actions' i]",
    "[class*='footer' i]",
    "[class*='header' i]",
    "[class*='meta' i]",
    "[class*='date' i]",
    "[class*='time' i]",
    "[class*='timestamp' i]",
    "[data-testid*='author' i]",
    "[data-testid*='user' i]",
    "[data-testid*='time' i]",
    "[data-testid*='toolbar' i]",
    "[data-testid*='action' i]",
    "[data-testid*='like' i]",
    "[data-testid*='reply' i]",
    "[data-testid*='share' i]",
    "time",
)

GENERIC_NESTED_COMMENT_SELECTORS = (
    "article[data-testid*='comment' i]",
    "article[data-testid*='tweet' i]",
    "[data-review-id]",
    "[data-bv-review-id]",
    "[data-testid*='comment' i]",
    "[data-testid*='review' i]",
    "[class*='comment-item' i]",
    "[class*='comment-card' i]",
    "[class*='reply-item' i]",
    "[class*='review-item' i]",
    "[class*='review-card' i]",
)

GENERIC_UI_ACTION_TOKEN_RE = re.compile(
    r"\\b(?:reply|replies|comment|comments|like|likes|share|shares|view|views|"
    r"repost|reposts|retweet|retweets|bookmark|bookmarks|follow|following|"
    r"translate|translation|report|copy link|show more|load more|sort by)\\b",
    re.IGNORECASE,
)

GENERIC_RATING_TEXT_RE = re.compile(
    r"\\b(?:\\d+(?:\\.\\d+)?\\s*(?:/\\s*5|out of\\s+5|stars?|星)|rated\\s+\\d+(?:\\.\\d+)?)\\b",
    re.IGNORECASE,
)

GENERIC_OWNER_RESPONSE_START_RE = re.compile(
    r"(?i)(?:^|[.!?\"'“”‘’]\s*)(?:hi|dear|hello)\s+[A-Z][A-Za-z .'\-]{1,40},?\s+"
    r"(?:(?:thank|thanks)\s+you|we\s+(?:appreciate|are\s+glad|look\s+forward))",
)
GENERIC_OWNER_RESPONSE_MARKER_RE = re.compile(
    r"(?i)\b(?:thank you(?:\s+(?:so|very)\s+much)?\s+for\s+(?:your|the)\s+(?:kind\s+)?(?:words|feedback|review|comments?)|"
    r"we(?:'|’)?re delighted (?:to hear|that you|you|to know)|"
    r"we are delighted (?:to hear|that you|you|to know)|"
    r"we(?:'|’)?re thrilled (?:to hear|that you|you|to know)|"
    r"your feedback means a lot to us|we truly appreciate your feedback|"
    r"we appreciate your feedback|your comments help us identify areas for improvement|"
    r"we'?re committed to making your next stay|(?:we\s+)?look forward to welcoming you(?:\s+back)?|"
    r"regards,\s*[^.]{0,80}\b(?:general manager|hotel manager|front office manager)|"
    r"(?:general manager|hotel manager|front office manager)\b)"
)

GENERIC_ITEM_HINT_RE = re.compile(
    r"comment|reply|review|message|post|thread|discussion|conversation",
    re.IGNORECASE,
)
GENERIC_META_HINT_RE = re.compile(
    r"author|user|avatar|profile|meta|time|date|timestamp|toolbar|actions|footer|header",
    re.IGNORECASE,
)
GENERIC_NON_COMMENT_RE = re.compile(
    r"video|playlist|recommend|related|sidebar|carousel|grid|feed|thumb|thumbnail|promo|banner|pod|ad-|sponsor",
    re.IGNORECASE,
)

GENERIC_ENGAGEMENT_MARKER_RE = re.compile(
    r"helpful(?:ness)?|found this helpful|helpful-vote|likes?|reactions?|thumbs?\s*up|upvotes?|vote(?:s)?\s+helpful|was this review helpful",
    re.IGNORECASE,
)

GENERIC_ENGAGEMENT_ATTR_RE = re.compile(
    r"helpful|helpfulness|like|reaction|upvote|vote|thumb",
    re.IGNORECASE,
)

# Engagement-pair regex captures the numeric value next to engagement markers
# in any of four common phrasings. Keeping it module-level avoids recompiling
# per node when scoring engagement markers.
_NUMERIC_ENGAGEMENT_PAIR_RE = re.compile(
    r"(?:(\d+)\s*(?:helpful(?:ness)?|likes?|reactions?|thumbs?\s*up|upvotes?|votes?))"
    r"|"
    r"(?:(?:helpful(?:ness)?|likes?|reactions?|thumbs?\s*up|upvotes?|votes?)\s*[:=-]?\s*(\d+))"
    r"|"
    r"(?:found this helpful\s*[:=-]?\s*(\d+))"
    r"|"
    r"(?:was this review helpful\s*[:=-]?\s*(\d+))",
    re.IGNORECASE,
)


def generic_debug(stage: str, **fields: Any) -> None:
    logger.info("[SCRAPER DEBUG][generic_%s] %s", stage, fields)


def node_signature(node) -> str:
    classes = " ".join(node.get("class", [])[:3]) if getattr(node, "get", None) else ""
    node_id = node.get("id", "") if getattr(node, "get", None) else ""
    return clean_text(f"{getattr(node, 'name', '')} {classes} {node_id}").lower()


def generic_attr_blob(element) -> str:
    if not getattr(element, "attrs", None):
        return ""

    parts: list[str] = []
    for key, value in element.attrs.items():
        if isinstance(value, list):
            value = " ".join(str(v) for v in value)
        elif value is None:
            value = ""
        parts.append(f"{key}={value}")
    return clean_text(" ".join(parts)).lower()


def has_explicit_review_card_marker(element) -> bool:
    signature = node_signature(element)
    attrs_blob = generic_attr_blob(element)
    context = f"{signature} {attrs_blob}"
    if re.search(r"\bbv-review-\d+\b", context, re.IGNORECASE):
        return True
    if re.search(r"\bdata-bv-review-id=\S+|\bdata-review-id=\S+", context, re.IGNORECASE):
        return True
    if re.search(r"\breview-card\b|\breview-item\b|\breview-entity\b", context, re.IGNORECASE):
        return True
    if re.search(r"\bitemtype=.*review\b", context, re.IGNORECASE) and has_review_body_descendant(element):
        return True
    return False

def has_review_body_descendant(element) -> bool:
    if not getattr(element, "select_one", None):
        return False
    return element.select_one(
        "[itemprop='reviewBody'], [class*='review-body' i], [class*='review-text' i], [data-testid*='reviewText' i], [data-testid*='review-text' i]"
    ) is not None


def has_review_meta_descendant(element) -> bool:
    if not getattr(element, "select_one", None):
        return False
    return element.select_one(
        "[itemprop='author'], [itemprop='datePublished'], [itemprop='dateCreated'], time, [class*='author' i], [class*='helpful' i]"
    ) is not None


def _contains_standalone_number_token(text: str, value: int) -> bool:
    if not text:
        return False
    token = str(int(value))
    token_len = len(token)
    idx = 0
    while True:
        pos = text.find(token, idx)
        if pos < 0:
            return False
        before_ok = pos == 0 or not text[pos - 1].isalnum()
        end = pos + token_len
        after_ok = end >= len(text) or not text[end].isalnum()
        if before_ok and after_ok:
            return True
        idx = pos + 1


def _contains_numeric_engagement_pair(text: str, value: int) -> bool:
    if not text:
        return False
    cleaned = clean_text(text)
    if not cleaned or not _contains_standalone_number_token(cleaned, value):
        return False

    target = str(int(value))
    for match in _NUMERIC_ENGAGEMENT_PAIR_RE.finditer(cleaned):
        for captured in match.groups():
            if captured == target:
                return True
    return False


def has_explicit_engagement_marker(element, expected_value: int | None = None) -> bool:
    if not getattr(element, "find_all", None):
        return False

    expected_num = int(expected_value) if expected_value and int(expected_value) > 0 else None
    nodes = [element, *element.find_all(True)]

    for node in nodes:
        context = f"{node_signature(node)} {generic_attr_blob(node)}"
        text = clean_text(node.get_text(" ", strip=True))

        attr_has_marker = GENERIC_ENGAGEMENT_ATTR_RE.search(context) is not None
        text_has_marker = False
        if text and len(text) <= 120 and not looks_like_timestamp_text(text):
            text_has_marker = GENERIC_ENGAGEMENT_MARKER_RE.search(text) is not None

        if not attr_has_marker and not text_has_marker:
            continue

        if expected_num is None:
            return True

        if attr_has_marker and _contains_numeric_engagement_pair(context, expected_num):
            return True
        if text_has_marker and _contains_numeric_engagement_pair(text, expected_num):
            return True

    return False

def numeric_author_value(author: str | None) -> int | None:
    cleaned = clean_text(author or "")
    if not cleaned:
        return None
    compact = cleaned.replace(",", "").strip()
    if re.fullmatch(r"\d{1,7}", compact):
        return int(compact)
    return None


def clean_generic_author_text(text: str) -> str:
    cleaned = clean_text(text)
    if not cleaned:
        return ""
    cleaned = re.split(r"\s*[\u00b7\u2022\u2027\u30fb|]\s*", cleaned, maxsplit=1)[0].strip()
    cleaned = re.sub(r"\b(?:1st|2nd|3rd\+?)\b.*$", "", cleaned, flags=re.IGNORECASE).strip(" ,-")
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned


TRAILING_AUTHOR_STOPWORDS = {
    "samsung", "galaxy", "hisense", "sony", "lg", "tv", "smart", "qled",
    "oled", "new", "zealand", "australia", "website", "product", "review",
    "reviews", "customer", "confirmed", "purchase", "authentic"
}


def _strip_wrapping_quotes(text: str) -> str:
    cleaned = clean_text(text)
    cleaned = re.sub(r"^[\"“”'‘’]+|[\"“”'‘’]+$", "", cleaned).strip()
    return cleaned


def _looks_like_person_name_fragment(text: str) -> bool:
    candidate = clean_generic_author_text(_strip_wrapping_quotes(text))
    if not candidate:
        return False
    if len(candidate) > 40:
        return False

    words = candidate.split()
    if not (1 <= len(words) <= 3):
        return False

    lowered_words = [word.lower() for word in words]
    if any(word in TRAILING_AUTHOR_STOPWORDS for word in lowered_words):
        return False

    all_title_like = True
    for word in words:
        if re.search(r"\d", word):
            return False
        if not re.fullmatch(r"[A-Z][A-Za-z'’\-]+", word):
            all_title_like = False
            break
    if not all_title_like:
        return False

    if len(words) == 1 and len(candidate) < 5:
        return False
    return True


def _strip_known_author_suffix(text: str, author: str | None) -> str:
    cleaned_text = _strip_wrapping_quotes(text)
    cleaned_author = clean_generic_author_text(author or "")
    if not cleaned_text or not cleaned_author:
        return cleaned_text

    author_re = re.escape(cleaned_author)
    suffix_re = re.compile(
        rf"^(?P<body>.+?)(?:\s*[\-–—|·,:]\s*|\s+){author_re}$",
        re.IGNORECASE,
    )
    match = suffix_re.match(cleaned_text)
    if not match:
        return cleaned_text

    body = clean_text(match.group("body"))
    if len(body) < 24:
        return cleaned_text
    return body


_TRAILING_AUTHOR_PATTERNS = (
    re.compile(r"^(?P<body>.+?[.!?…\"”'])\s+(?P<author>[A-Z][A-Za-z'’\-]+(?:\s+[A-Z][A-Za-z'’\-]+){1,2})$"),
    re.compile(r"^(?P<body>.+?)\s+[\-–—|·,:]\s*(?P<author>[A-Z][A-Za-z'’\-]+(?:\s+[A-Z][A-Za-z'’\-]+){0,2})$"),
)


def _split_trailing_author_like_suffix(text: str) -> tuple[str, str | None]:
    cleaned_text = _strip_wrapping_quotes(text)
    if not cleaned_text:
        return "", None

    for pattern in _TRAILING_AUTHOR_PATTERNS:
        match = pattern.match(cleaned_text)
        if not match:
            continue
        body = clean_text(match.group("body"))
        author = clean_generic_author_text(match.group("author"))
        if len(body) < 24:
            continue
        if not _looks_like_person_name_fragment(author):
            continue
        return body, author

    return cleaned_text, None


def reconcile_generic_body_and_author(text: str, author: str | None) -> tuple[str, str | None, dict[str, Any]]:
    cleaned_text = _strip_wrapping_quotes(text)
    cleaned_author = clean_generic_author_text(author or "") or None
    original_text = cleaned_text
    changed = False
    inferred_author = False

    if cleaned_author:
        stripped = _strip_known_author_suffix(cleaned_text, cleaned_author)
        if stripped != cleaned_text:
            cleaned_text = stripped
            changed = True
    else:
        stripped, inferred = _split_trailing_author_like_suffix(cleaned_text)
        if inferred:
            cleaned_text = stripped
            cleaned_author = inferred
            changed = True
            inferred_author = True

    return cleaned_text, cleaned_author, {
        "changed": changed,
        "inferred_author": inferred_author,
        "original_text": original_text if changed else None,
    }


def looks_like_generic_author_text(text: str) -> bool:
    cleaned = clean_generic_author_text(text)
    lowered = cleaned.lower()
    if not lowered:
        return False

    if numeric_author_value(cleaned) is not None:
        return False
    if looks_like_timestamp_text(cleaned):
        return False
    if "verified purchase" in lowered or "local guide" in lowered:
        return False
    if GENERIC_RATING_TEXT_RE.search(lowered):
        return False

    bad_markers = (
        "follow",
        "following",
        "reply",
        "replies",
        "like",
        "likes",
        "comment",
        "comments",
        "edited",
        "ago",
        "hour",
        "day",
        "week",
        "month",
        "year",
        "view",
        "views",
        "share",
        "report",
        "copy link",
        "premium profile",
        "open to work",
        "top voice",
        "verified purchase",
        "helpful",
        "customer review",
        "review was collected",
    )
    if any(marker in lowered for marker in bad_markers):
        return False

    if re.search(r"https?://|www\\.|@", lowered):
        return False
    if len(cleaned) > 60 or len(cleaned.split()) > 6:
        return False
    if len(cleaned) <= 1:
        return False

    # A display name can be CJK, Latin, or short handle-like text, but it should
    # not look like a full sentence.
    if len(cleaned.split()) >= 4 and re.search(r"[.!?。！？]", cleaned):
        return False

    return True

def extract_generic_author(element) -> str | None:
    author = ""
    for selector in GENERIC_AUTHOR_SELECTORS:
        for node in element.select(selector):
            text = clean_generic_author_text(node.get_text(" ", strip=True))
            if not text:
                continue
            if looks_like_generic_author_text(text):
                author = text
                break
        if author:
            break

    if not author:
        for selector in ("h1", "h2", "h3", "h4", "strong", "[role='heading']"):
            for node in element.select(selector):
                text = clean_generic_author_text(node.get_text(" ", strip=True))
                if not text:
                    continue
                if looks_like_generic_author_text(text):
                    author = text
                    break
            if author:
                break

    if not author:
        for child in element.find_all(True, recursive=False):
            child_ctx = node_signature(child)
            if not GENERIC_META_HINT_RE.search(child_ctx):
                continue
            text = clean_generic_author_text(child.get_text(" ", strip=True))
            if not text:
                continue
            if looks_like_generic_author_text(text):
                author = text
                break

    return author or None


def looks_like_timestamp_text(text: str) -> bool:
    lowered = clean_text(text).lower()
    if not lowered:
        return False

    if len(lowered) > 48:
        return False

    relative_patterns = (
        r"\b\d+\s*(?:s|sec|secs|m|min|mins|h|hr|hrs|d|day|days|w|wk|wks|mo|mos|y|yr|yrs)\b",
        r"\bjust now\b",
        r"\byesterday\b",
        r"\btoday\b",
        r"\b\d+\s*(?:minutes?|hours?|days?|weeks?|months?|years?)\s+ago\b",
        r"\bedited\s+\d+\s*(?:m|min|h|d|w|mo|y)\b",
    )
    if any(re.search(pattern, lowered) for pattern in relative_patterns):
        return True

    absolute_patterns = (
        r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\b",
        r"\b\d{4}-\d{1,2}-\d{1,2}\b",
        r"\b\d{1,2}/\d{1,2}/\d{2,4}\b",
        r"\b\d{1,2}:\d{2}\b",
    )
    if any(re.search(pattern, lowered) for pattern in absolute_patterns):
        return True

    return False


def extract_generic_timestamp(element) -> str | None:
    for selector in GENERIC_TIME_SELECTORS:
        for node in element.select(selector):
            text = clean_text(
                node.get("datetime")
                or node.get("title")
                or node.get("aria-label")
                or node.get_text(" ", strip=True)
            )
            if not text:
                continue
            if not looks_like_timestamp_text(text):
                continue
            normalized = normalize_timestamp(text)
            if normalized:
                return normalized
    return None


def looks_like_profile_or_action_bundle(text: str) -> bool:
    lowered = clean_text(text).lower()
    if not lowered:
        return True

    meta_markers = (
        "open to work",
        "premium profile",
        "reaction button state",
        "follow",
        "3rd+",
        "2nd+",
        "1st",
    )
    hits = sum(1 for marker in meta_markers if marker in lowered)
    if hits >= 2:
        return True
    if " reaction " in f" {lowered} " and " reply" in lowered and " like" in lowered:
        return True
    return False


def looks_like_main_post_or_article_body(element) -> bool:
    classes = " ".join(element.get("class", []))
    el_id = element.get("id", "") or ""
    role = element.get("role", "") or ""
    attrs = " ".join(
        f"{key}={value}" for key, value in element.attrs.items()
        if isinstance(value, str)
    )
    context = f"{element.name} {classes} {el_id} {role} {attrs}".lower()

    if re.search(
        r"itemprop=reviewbody|itemprop=review|\bbv-review\b|\bbv-rnr\b|\breviews_container\b|\bdata-review-id\b|\bdata-bv-review-id\b",
        context,
        re.IGNORECASE,
    ):
        return False

    main_post_patterns = (
        r"\barticle\b",
        r"\bpost\b",
        r"\bstatus\b",
        r"\bmain\b",
        r"\bprimary\b",
        r"\bcontent\b",
        r"\bthread\b",
        r"\btweet\b",
        r"\bfeed-item\b",
        r"\bpost-body\b",
        r"\barticle-body\b",
    )
    if any(re.search(pattern, context) for pattern in main_post_patterns):
        if not re.search(r"comment|reply|review", context):
            return True

    for parent in element.parents:
        if not getattr(parent, "attrs", None):
            continue
        parent_ctx = (" ".join(parent.get("class", [])) + " " + (parent.get("id", "") or "")).lower()
        if re.search(r"\bbv-review\b|\bbv-rnr\b|\breviews_container\b", parent_ctx, re.IGNORECASE):
            continue
        if re.search(r"\b(article|main-content|post-content|tweet|status|thread)\b", parent_ctx):
            if not re.search(r"comment|reply|review", parent_ctx):
                return True

    return False


def looks_like_ui_overlay_element(element) -> bool:
    if not getattr(element, "attrs", None):
        return False

    role = clean_text(str(element.get("role") or "")).lower()
    attrs_blob = " ".join(
        str(value)
        for value in element.attrs.values()
        if isinstance(value, str)
    ).lower()
    context = f"{node_signature(element)} {role} {attrs_blob}"
    if role in {"dialog", "alertdialog", "menu", "navigation"}:
        return True
    return GENERIC_UI_OVERLAY_RE.search(context) is not None


def looks_like_navigation_or_taxonomy_text(text: str) -> bool:
    lowered = clean_text(text).lower()
    if not lowered:
        return False

    nav_markers = (
        "shop all",
        "back ",
        "all featured brands",
        "gift cards",
        "check your balance",
        "corporate gift cards",
        "clearance",
        "deals & catalogues",
        "products on sale",
        "installation services",
        "buy gift cards",
        "join perks",
        "latest in tech",
        "latest in movies",
        "latest in games",
        "latest in music",
        "competition winners",
        "news & reviews",
        "shop by brand",
        "brands back",
    )
    hits = sum(1 for marker in nav_markers if marker in lowered)
    if hits >= 2:
        return True

    # The 12-word ceiling falsely flags prose comments that legitimately start
    # with "back" (e.g. "back when I was younger this happened to me").
    # Real back-button nav labels are short ("Back", "Back to Home",
    # "Back ShopAll"); 4 words is enough headroom to catch nav while leaving
    # prose alone. The combined `back + nav-noun` rule below still catches
    # multi-token nav like "back deals clearance".
    if lowered.startswith("back ") and len(lowered.split()) <= 4:
        return True

    if "shop all" in lowered and len(lowered.split()) <= 20:
        return True

    if re.search(r"\b(?:back|shop all)\b", lowered) and re.search(r"\b(?:brand|brands|deals|clearance|services|gift cards|catalogues)\b", lowered):
        return True

    if lowered.count(" shop all") >= 1 and lowered.count(" back ") >= 1:
        return True

    if len(lowered) < 240 and re.search(r"\b(?:graphics cards|keyboards and mice|adaptors, cables and chargers|it accessories|pc parts)\b", lowered):
        return True

    # Mega-menu "X Back X ..." pattern: a category phrase that repeats with
    # "back" between the two occurrences. Common in retailer navigation where
    # opening a category submenu duplicates the category header around a back
    # button (e.g. "New Computers & Tablets Back New Computers & Tablets Apple
    # iPad Air M4 Apple MacBook ..."). Only flag when:
    #   - the whole text has at least 6 words (avoids "no back no")
    #   - the text lacks sentence punctuation (legitimate prose like "When I
    #     was younger, back when I was younger." stays unfiltered)
    # X can be 1-9 words wide so 1-2 word category names ("Audio", "Kitchen
    # appliances") and longer headers ("New Computers & Tablets") both match.
    word_count = len(lowered.split())
    if word_count >= 6 and not re.search(r"[.!?。！？]", lowered):
        if re.search(r"\b([\w&]+(?:\s+[\w&]+){0,8}?)\s+back\s+\1\b", lowered):
            return True

    return False


def looks_like_promotional_or_ui_text(text: str) -> bool:
    lowered = clean_text(text).lower()
    if not lowered:
        return True

    if any(marker in lowered for marker in EXTRA_NOISE_MARKERS):
        return True

    if re.search(r"\$\s?\d+(?:\.\d+)?\s*/\s*(?:mo|month)", lowered):
        return True
    if lowered.startswith("translated from ") or lowered.startswith("show original"):
        return True
    if lowered.startswith("show translation") or lowered.startswith("translate post"):
        return True

    action_hits = len(GENERIC_UI_ACTION_TOKEN_RE.findall(lowered))
    word_count = len(lowered.split())
    if action_hits >= 4 and word_count <= 36:
        return True
    if action_hits >= 6:
        return True

    if looks_like_navigation_or_taxonomy_text(lowered):
        return True
    return False


def looks_like_aggregated_thread_text(text: str) -> bool:
    if not text:
        return True

    cleaned = clean_text(text)
    lowered = cleaned.lower()
    if len(lowered) > 1200:
        return True

    meta_hits = 0
    for marker in (
        "show translation",
        "view quotes",
        "views",
        "reposts",
        "replies",
        "reply",
        "following",
        "post your reply",
        "translated from",
        "show original",
        "promoted",
        "sponsored",
        "copy link",
        "report",
        "share",
        "sort by",
    ):
        if marker in lowered:
            meta_hits += 1
    if meta_hits >= 2 and len(cleaned.split()) <= 80:
        return True
    if meta_hits >= 4:
        return True

    # Thread/list containers often concatenate several short comments with the
    # same action bundle.
    action_hits = len(GENERIC_UI_ACTION_TOKEN_RE.findall(lowered))
    if action_hits >= 5 and len(cleaned) > 160:
        return True

    sentence_like_blocks = re.split(r"(?<=[.!?。！？])\s+", cleaned)
    long_blocks = [block for block in sentence_like_blocks if len(block) >= 24]
    if len(long_blocks) >= 5 and action_hits >= 2:
        return True

    return False


def _remove_noisy_descendants(fragment: BeautifulSoup) -> None:
    for selector in GENERIC_NOISY_DESCENDANT_SELECTORS:
        for noisy in fragment.select(selector):
            noisy.decompose()


def _remove_nested_comment_descendants(fragment: BeautifulSoup, original_node_name: str | None = None) -> None:
    for selector in GENERIC_NESTED_COMMENT_SELECTORS:
        for nested in fragment.select(selector):
            # If the cloned fragment itself is a comment card, BeautifulSoup will
            # wrap it as the root tag. We only want to remove nested cards, not
            # the candidate itself.
            if nested.name == original_node_name and nested.parent and nested.parent.name in {"[document]", "body", "html"}:
                continue
            nested.decompose()


def _extract_clean_candidate_text(candidate, *, remove_nested_comments: bool = True) -> str:
    if not getattr(candidate, "get_text", None):
        return ""

    fragment = BeautifulSoup(str(candidate), "html.parser")
    if remove_nested_comments:
        _remove_nested_comment_descendants(fragment, getattr(candidate, "name", None))
    _remove_noisy_descendants(fragment)
    return clean_text(fragment.get_text(" ", strip=True))


def sanitize_generic_body_text(text: str) -> str:
    cleaned = clean_text(text)
    if not cleaned:
        return ""

    starts = [
        match.start()
        for pattern in (GENERIC_OWNER_RESPONSE_START_RE, GENERIC_OWNER_RESPONSE_MARKER_RE)
        for match in [pattern.search(cleaned)]
        if match
    ]
    if starts:
        cut_at = min(starts)
        if cut_at <= 0:
            return ""
        cleaned = clean_text(cleaned[:cut_at].rstrip(" .,;:!?-|/\"'“”‘’"))

    cleaned = re.sub(r"reaction button state\s*:.*$", "", cleaned, flags=re.IGNORECASE)
    # Strip a trailing UI button row only when at least two UI tokens chain in
    # sequence (typical of "Copy link Report Share Follow"). The previous
    # version matched a single bare token like "report" / "share" / "follow"
    # in alternation with `.*$`, truncating prose comments such as
    # "Please report this issue" / "would share with friends".
    cleaned = re.sub(
        r"\b(?:copy link|report|share|follow|following|view analytics)\b"
        r"(?:\s+(?:copy link|report|share|follow|following|view analytics|like|reply|send|likes?|replies?|comments?|view\s+replies?))+\s*$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    # Strip a trailing "(separator) likes/replies/comments" UI suffix. The
    # previous version also accepted plain whitespace before the keyword and
    # included bare "like" / "reply" / "comment" / "follow", which truncated
    # any prose containing those common English words. We now require an
    # explicit UI separator (one of \u00b7 \u2022 \u2027 \u30fb | /) and drop
    # the singular bare forms; plural keywords are kept since UI counters
    # typically use plurals.
    cleaned = re.sub(
        r"\s*[\u00b7\u2022\u2027\u30fb|/]\s*(?:likes?|replies?|comments?)\b[\s\S]*$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    # Strip a numeric-count UI footer ("5 likes Reply 12 view replies"). The
    # tail consumption is restricted to chained UI tokens so prose that
    # mentions a count (e.g. "I had 3 replies but ignored them") is not
    # swallowed by `.*$`.
    cleaned = re.sub(
        r"\b\d[\d,]*(?:\.\d+)?\s*[kmb万亿]?\s*(?:likes?|replies?|comments?|views?|shares?)\b"
        r"(?:\s+(?:"
        r"Reply|Like|Share|Send"
        r"|\d[\d,]*(?:\.\d+)?\s*[kmb万亿]?(?:\s+(?:likes?|replies?|comments?|views?|shares?))?"
        r"|view\s+(?:(?:all\s+)?\d[\d,]*(?:\.\d+)?\s*[kmb万亿]?\s+)?repl(?:y|ies)"
        r"))*"
        r"\s*$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    cleaned = re.sub(r"^[\u00b7\u2022\u2027\u30fb|/\s]+|[\u00b7\u2022\u2027\u30fb|/\s]+$", "", cleaned)

    if looks_like_profile_or_action_bundle(cleaned):
        return ""
    if looks_like_navigation_or_taxonomy_text(cleaned):
        return ""

    return cleaned


def score_comment_body_candidate(candidate, item) -> tuple[float, str] | None:
    raw_text = _extract_clean_candidate_text(candidate)
    if not raw_text:
        return None
    if looks_like_noise_text(raw_text):
        return None
    text = sanitize_generic_body_text(raw_text)
    if not text:
        return None
    if len(text) < 3 or len(text) > 1500:
        return None
    if looks_like_aggregated_thread_text(text):
        return None
    if looks_like_promotional_or_ui_text(text):
        return None
    if looks_like_navigation_or_taxonomy_text(text):
        return None
    if not looks_like_comment(text):
        # Allow short CJK comments and short review-like answers when the
        # surrounding card provides strong review/comment signals.
        signature_blob = f"{node_signature(candidate)} {node_signature(item)} {generic_attr_blob(item)}"
        strong_context = re.search(r"comment|reply|review|message|bv-|data-review-id", signature_blob, re.IGNORECASE)
        if not (strong_context and (len(text) >= 3 or re.search(r"[\u4e00-\u9fff]", text))):
            return None

    signature = node_signature(candidate)
    score = 0.0
    score += min(len(text), 420) / 40
    if GENERIC_ITEM_HINT_RE.search(signature):
        score += 2.2
    if re.search(r"body|content|text|quote|message", signature, re.IGNORECASE):
        score += 1.5
    if candidate.name in {"blockquote", "p"}:
        score += 0.8
    if candidate is item:
        score -= 1.0
    if len(text.split()) >= 8:
        score += 0.8
    if re.search(r"[\u4e00-\u9fff]", text) and len(text) >= 4:
        score += 0.5

    interactive_descendants = len(candidate.find_all(["time", "button", "svg", "img", "a"], recursive=False))
    descendant_text_blocks = sum(
        1
        for child in candidate.find_all(TEXT_TAGS)
        if 15 <= len(_extract_clean_candidate_text(child, remove_nested_comments=False)) <= 800
    )
    if candidate.find(["time", "button", "svg", "img"], recursive=False):
        score -= 0.8
    if interactive_descendants >= 2:
        score -= min(1.6, interactive_descendants * 0.4)
    if descendant_text_blocks >= 5:
        score -= 1.8
    elif descendant_text_blocks >= 3:
        score -= 0.9
    if looks_like_profile_or_action_bundle(raw_text):
        score -= 4.0
    if score <= 0:
        return None
    return score, text


def extract_best_comment_body(element) -> str:
    candidates: list[tuple[float, str]] = []
    seen_texts: set[str] = set()

    for selector in GENERIC_BODY_SELECTORS:
        for candidate in element.select(selector):
            # Avoid body candidates that are actually nested comment cards.
            if candidate is not element and has_explicit_review_card_marker(candidate):
                continue
            score_text = score_comment_body_candidate(candidate, item=element)
            if not score_text:
                continue
            score, text = score_text
            key = clean_text(text).lower()
            if key in seen_texts:
                continue
            seen_texts.add(key)
            candidates.append((score, text))

    for child in element.find_all(TEXT_TAGS, recursive=False):
        score_text = score_comment_body_candidate(child, item=element)
        if not score_text:
            continue
        score, text = score_text
        key = clean_text(text).lower()
        if key in seen_texts:
            continue
        seen_texts.add(key)
        candidates.append((score, text))

    if candidates:
        candidates.sort(key=lambda item: (item[0], len(item[1])), reverse=True)
        return candidates[0][1]

    direct_text = sanitize_generic_body_text(_extract_clean_candidate_text(element))
    if not direct_text:
        return ""
    if len(direct_text) > 1200:
        return ""
    if looks_like_aggregated_thread_text(direct_text):
        return ""
    if looks_like_promotional_or_ui_text(direct_text):
        return ""
    if looks_like_navigation_or_taxonomy_text(direct_text):
        return ""
    if not looks_like_comment(direct_text) or looks_like_noise_text(direct_text):
        signature_blob = f"{node_signature(element)} {generic_attr_blob(element)}"
        strong_context = re.search(r"comment|reply|review|message|bv-|data-review-id", signature_blob, re.IGNORECASE)
        if not (strong_context and (len(direct_text) >= 3 or re.search(r"[\u4e00-\u9fff]", direct_text))):
            return ""
    return direct_text

def score_generic_comment_item(
    element,
    text: str,
    author: str | None,
    timestamp: str | None,
    engagement: int,
) -> float:
    signature = node_signature(element)
    attrs_blob = generic_attr_blob(element)
    full_text = clean_text(element.get_text(" ", strip=True))
    lowered_full = full_text.lower()
    lowered_text = clean_text(text).lower()
    explicit_review_card = has_explicit_review_card_marker(element)
    review_body_descendant = has_review_body_descendant(element)
    review_widget_marker = explicit_review_card or review_body_descendant or "bv-" in attrs_blob
    score = 0.0

    if re.search(r"comment|reply|review", signature, re.IGNORECASE):
        score += 2.8
    if explicit_review_card:
        score += 1.8
    elif review_body_descendant:
        score += 1.0
    if "bv-" in attrs_blob:
        score += 0.6
    if author:
        score += 1.0
    if timestamp:
        score += 0.8
    if engagement > 0:
        score += 1.2

    if re.search(r"\blike\b", lowered_full) and re.search(r"\breply\b", lowered_full):
        score += 1.6
    elif re.search(r"\blike\b|\breply\b|\bhelpful\b|\breaction\b", lowered_full):
        score += 0.8

    if re.search(r"\b(?:\d+\s*[kmb]?|one|two|three)\b.*\b(?:reply|replies|likes?|reactions?)\b", lowered_full):
        score += 0.8

    if "review was collected as part of a promotion" in lowered_text:
        score += 0.4

    negative_markers = (
        "reposted this",
        "posted this",
        "followers",
        "follow",
        "show more results",
        "newsletter",
        "news update",
        "shared this",
        "see translation",
        "view analytics",
        "promoted",
        "sponsored",
    )
    score -= sum(1.2 for marker in negative_markers if marker in lowered_full)

    if looks_like_profile_or_action_bundle(lowered_text):
        score -= 1.5
    if looks_like_navigation_or_taxonomy_text(text):
        score -= 4.0
    if len(lowered_text.split()) < 4 and not re.search(r"[\u4e00-\u9fff]", lowered_text):
        score -= 0.8
    action_hits = len(GENERIC_UI_ACTION_TOKEN_RE.findall(lowered_full))
    if action_hits >= 4 and len(lowered_text) < 120:
        score -= 2.0
    if not author and not timestamp and engagement <= 0:
        if review_widget_marker or len(lowered_text.split()) >= 16:
            score -= 0.6
        else:
            score -= 2.0

    return score


def looks_like_generic_non_comment_element(element, selector: str) -> bool:
    if looks_like_ui_overlay_element(element):
        return True

    explicit_review_card = has_explicit_review_card_marker(element)
    review_body_descendant = has_review_body_descendant(element)

    classes = " ".join(element.get("class", []))
    el_id = element.get("id", "") or ""
    attrs = " ".join(
        str(value)
        for key, value in element.attrs.items()
        if key.startswith("data-") and isinstance(value, str)
    )
    context = f"{selector} {classes} {el_id} {attrs}".lower()
    strong_comment_signal = len(re.findall(r"comment|reply|review", context, re.IGNORECASE)) >= 2

    if explicit_review_card and not review_body_descendant:
        text_preview = clean_text(element.get_text(" ", strip=True))[:500].lower()
        if not looks_like_profile_or_action_bundle(text_preview) and not looks_like_navigation_or_taxonomy_text(text_preview):
            return False

    if strong_comment_signal:
        text_preview = clean_text(element.get_text(" ", strip=True))[:500].lower()
        if not looks_like_profile_or_action_bundle(text_preview) and "post your reply" not in text_preview:
            return False

    if GENERIC_NON_COMMENT_RE.search(context) and not strong_comment_signal and not explicit_review_card:
        return True

    if re.search(r"tweet|status|post|thread|main|primary|article", context):
        if not re.search(r"comment|reply|review", context) and not explicit_review_card:
            return True

    nested_comment_like_children = 0
    for child in element.find_all(True, recursive=False):
        child_context = " ".join(child.get("class", [])) + " " + (child.get("id", "") or "")
        if re.search(r"comment|reply|review", child_context, re.IGNORECASE):
            nested_comment_like_children += 1
        if nested_comment_like_children >= 2 and not explicit_review_card:
            return True

    if len(element.find_all(["article", "li"], recursive=False)) >= 3 and re.search(r"comment|reply|review", context) and not explicit_review_card:
        return True

    text_preview = clean_text(element.get_text(" ", strip=True))[:500].lower()
    if "show translation" in text_preview and "view quotes" in text_preview:
        return True
    if "post your reply" in text_preview:
        return True
    if looks_like_navigation_or_taxonomy_text(text_preview):
        return True
    if looks_like_promotional_or_ui_text(text_preview):
        return True

    return False


def find_generic_review_roots(soup):
    roots: list[Any] = []
    seen: set[int] = set()

    for selector in GENERIC_REVIEW_ROOT_SELECTORS:
        for node in soup.select(selector):
            explicit_review_card = has_explicit_review_card_marker(node)
            text = clean_text(node.get_text(" ", strip=True))
            if len(text) < 40 and not explicit_review_card:
                continue

            review_body_descendant = has_review_body_descendant(node)
            review_meta_descendant = has_review_meta_descendant(node)

            comment_like_count = 0
            for child_selector in GENERIC_COMMENT_SELECTORS:
                comment_like_count += len(node.select(child_selector))
                if comment_like_count >= 2:
                    break

            if explicit_review_card and (review_body_descendant or review_meta_descendant or len(text.split()) >= 12):
                node_id = id(node)
                if node_id in seen:
                    continue
                seen.add(node_id)
                roots.append(node)
                continue

            if comment_like_count < 2:
                if not review_body_descendant:
                    continue
                if not review_meta_descendant and len(text.split()) < 12:
                    continue
                if not re.search(r"review|comment|reply", selector, re.IGNORECASE):
                    continue

            node_id = id(node)
            if node_id in seen:
                continue
            seen.add(node_id)
            roots.append(node)

    return roots
