"""
Google Reviews-specific normal/basic scraping helpers.

Fixed version focuses on:
1. Avoiding whole-card / metadata pollution when extracting review text.
2. Avoiding false helpful/like counts from broad buttons.
3. Supporting more Google rating/helpful aria-label formats.
4. Preventing duplicate cards from filling max_comments before final dedupe.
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
from ..shared.common import select_first_text

logger = logging.getLogger(__name__)


def _google_reviews_debug(stage: str, **fields):
    logger.info("[SCRAPER DEBUG][google_reviews_%s] %s", stage, fields)


GOOGLE_REVIEW_CONTAINERS = (
    "div[data-review-id]",
    "div.jftiEf",
    "div.gws-localreviews__google-review",
    "div[data-review-id][role='article']",
)

GOOGLE_REVIEW_ROOT_SELECTORS = (
    "div.m6QErb[aria-label]",
    "div[role='feed']",
    "div[aria-label*='review' i]",
)

GOOGLE_REVIEW_TEXT_SELECTORS = (
    ".wiI7pd",
    ".MyEned",
    "span.wiI7pd",
    "span.MyEned",
    "span[jslog][lang]",
    "div[data-review-id] span[lang]",
    "div[data-review-id] div[lang]",
    "[data-expandable-section] span",
    "[data-expandable-section] div",
    ".review-full-text",
    ".review-snippet",
    "div[data-review-id] span[jsname]",
)

GOOGLE_REVIEW_AUTHOR_SELECTORS = (
    ".d4r55",
    ".TSUbDb a",
    "a[href*='/contrib/']",
)

GOOGLE_REVIEW_TIME_SELECTORS = (
    ".rsqaWe",
    ".dehysf",
    "span[class*='rsqaWe']",
)

GOOGLE_REVIEW_RATING_SELECTORS = (
    "[role='img'][aria-label*='star' i]",
    "span[aria-label*='star' i]",
    "[aria-label*='星']",
    "[aria-label*='stars' i]",
)

# Keep this intentionally narrow. Broad selectors such as button[jsaction*='pane.review']
# can match share/report/more buttons and cause unrelated numbers to be parsed as likes.
GOOGLE_REVIEW_HELPFUL_SELECTORS = (
    "button[aria-label*='helpful' i]",
    "span[aria-label*='helpful' i]",
    "button[aria-label*='like' i]",
    "span[aria-label*='like' i]",
    "button[aria-label*='有用']",
    "span[aria-label*='有用']",
    "button[aria-label*='赞']",
    "span[aria-label*='赞']",
)

GOOGLE_REVIEW_TEXT_CLEAN_SELECTORS = (
    "script",
    "style",
    "svg",
    "img",
    "button",
    "[role='button']",
    "[role='img']",
    "[aria-label*='star' i]",
    "[aria-label*='星']",
    ".d4r55",
    ".TSUbDb",
    ".rsqaWe",
    ".dehysf",
    ".RfnDt",      # Local Guide / review count metadata
    ".kvMYJc",     # star wrapper on many Google pages
    ".DU9Pgb",     # action row on many Google pages
    ".GBkF3d",     # translated/original controls on some layouts
)

GOOGLE_REVIEW_UI_TEXT_RE = re.compile(
    r"^(?:"
    r"more|less|read more|show more|see more|"
    r"translate|translated by google|original|"
    r"share|report|helpful|like|"
    r"更多|收起|展开|显示更多|查看更多|翻译|由 google 翻译|原文|分享|举报|有用|赞"
    r")$",
    re.IGNORECASE,
)

GOOGLE_REVIEW_OWNER_RESPONSE_RE = re.compile(
    r"^(?:response from the owner|owner response|商家回复|店主回复|业主回复)\b",
    re.IGNORECASE,
)


def scrape_google_reviews_comments(html: str, max_comments: int = 100) -> list[CommentItem]:
    if not html or max_comments <= 0:
        return []

    soup = BeautifulSoup(html, "html.parser")
    comments: list[CommentItem] = []
    seen_keys: set[str] = set()
    candidate_count = 0
    skipped_duplicate_count = 0
    skipped_noise_count = 0

    for element, selector in _iter_google_review_elements(soup):
        candidate_count += 1
        if len(comments) >= max_comments:
            break

        author = select_first_text(element, GOOGLE_REVIEW_AUTHOR_SELECTORS) or None
        timestamp_text = select_first_text(element, GOOGLE_REVIEW_TIME_SELECTORS)
        rating = _extract_google_review_rating(element)

        text = _extract_google_review_text(element, author=author, timestamp_text=timestamp_text)
        text = clean_text(text)
        if not text or not _looks_like_google_review_comment(text, rating=rating):
            skipped_noise_count += 1
            continue
        if looks_like_noise_text(text) or _looks_like_google_review_noise(text):
            skipped_noise_count += 1
            continue

        helpful = _extract_google_review_helpful_count(element)
        review_id = element.get("data-review-id") or element.get("jslog")

        # Do not include review_id in the primary dedupe key. Google can render the
        # same review in multiple DOM nodes with different volatile jslog values.
        stable_key = "|".join(
            filter(
                None,
                [
                    clean_text(author).lower() if author else "",
                    clean_text(text).lower(),
                    clean_text(timestamp_text).lower(),
                ],
            )
        )
        dedupe_key = stable_key or review_id or f"node-{id(element)}"
        if dedupe_key in seen_keys:
            skipped_duplicate_count += 1
            continue
        seen_keys.add(dedupe_key)

        comments.append(CommentItem(
            source_comment_id=review_id,
            text=text,
            timestamp=normalize_timestamp(timestamp_text) if timestamp_text else None,
            likes=helpful,
            score=helpful,
            is_reply=False,
            reply_depth=0,
            user={
                "display_name": author,
                "account_age_days": None,
                "country": None,
            },
            metadata={
                "platform": "GoogleReviews",
                "source": "dom",
                "selector": selector,
                "rating": rating,
            },
        ))

    _google_reviews_debug(
        "extraction",
        candidate_count=candidate_count,
        parsed_count=len(comments),
        skipped_duplicate_count=skipped_duplicate_count,
        skipped_noise_count=skipped_noise_count,
    )

    return apply_rank(dedupe_comments(comments)[:max_comments])


def _iter_google_review_elements(soup: BeautifulSoup):
    seen: set[str] = set()

    for root in _find_google_review_roots(soup):
        for selector in GOOGLE_REVIEW_CONTAINERS:
            for element in root.select(selector):
                if not isinstance(element, Tag):
                    continue
                if not _looks_like_single_google_review(element):
                    continue
                key = element.get("data-review-id") or element.get("jslog") or f"node-{id(element)}"
                if key in seen:
                    continue
                seen.add(key)
                yield element, selector

    for selector in GOOGLE_REVIEW_CONTAINERS:
        for element in soup.select(selector):
            if not isinstance(element, Tag):
                continue
            if not _looks_like_single_google_review(element):
                continue
            key = element.get("data-review-id") or element.get("jslog") or f"node-{id(element)}"
            if key in seen:
                continue
            seen.add(key)
            yield element, selector


def _find_google_review_roots(soup: BeautifulSoup) -> list[Tag]:
    roots: list[Tag] = []
    seen: set[int] = set()

    for selector in GOOGLE_REVIEW_ROOT_SELECTORS:
        for node in soup.select(selector):
            if not isinstance(node, Tag):
                continue
            review_count = 0
            for review_selector in GOOGLE_REVIEW_CONTAINERS:
                review_count += len(node.select(review_selector))
                if review_count >= 2:
                    break
            if review_count < 2:
                continue
            node_id = id(node)
            if node_id in seen:
                continue
            seen.add(node_id)
            roots.append(node)

    return roots


def _looks_like_single_google_review(element: Tag) -> bool:
    nested_review_count = 0
    for selector in GOOGLE_REVIEW_CONTAINERS:
        nested_review_count += len(element.select(selector))
        if nested_review_count > 1:
            break

    attrs_blob = " ".join(
        [
            element.get("data-review-id", "") or "",
            element.get("jslog", "") or "",
            " ".join(element.get("class", [])),
        ]
    ).lower()

    signal_count = 0
    if element.get("data-review-id"):
        signal_count += 1
    if select_first_text(element, GOOGLE_REVIEW_AUTHOR_SELECTORS):
        signal_count += 1
    if select_first_text(element, GOOGLE_REVIEW_TIME_SELECTORS):
        signal_count += 1
    if _extract_google_review_rating(element) is not None:
        signal_count += 1
    if _extract_google_review_text(element):
        signal_count += 1

    # A root/container that merely wraps several review cards should not be
    # treated as a review itself. jftiEf is usually the single card class, so it
    # is allowed even when Google nests small internal nodes inside it.
    if nested_review_count > 1 and "jftief" not in attrs_blob and not element.get("data-review-id"):
        return False

    return signal_count >= 2


def _extract_google_review_text(
    element: Tag,
    *,
    author: str | None = None,
    timestamp_text: str | None = None,
) -> str:
    candidates: list[str] = []
    seen: set[str] = set()
    author_clean = clean_text(author)
    timestamp_clean = clean_text(timestamp_text)

    for selector in GOOGLE_REVIEW_TEXT_SELECTORS:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            text = _clean_google_review_text(_extract_clean_text_from_node(node))
            if not _is_viable_google_review_text(text, author=author_clean, timestamp_text=timestamp_clean):
                continue
            lowered = text.lower()
            if lowered in seen:
                continue
            seen.add(lowered)
            candidates.append(text)

    # Fallback: use a cleaned copy of likely text-bearing nodes, but remove
    # metadata/actions first to avoid whole-card pollution.
    if not candidates:
        for node in element.select("span, div, p"):
            if not isinstance(node, Tag):
                continue
            text = _clean_google_review_text(_extract_clean_text_from_node(node))
            if not _is_viable_google_review_text(text, author=author_clean, timestamp_text=timestamp_clean):
                continue
            lowered = text.lower()
            if lowered in seen:
                continue
            seen.add(lowered)
            candidates.append(text)

    if not candidates:
        return ""

    return max(candidates, key=_score_google_review_text_candidate)


def _extract_clean_text_from_node(node: Tag) -> str:
    fragment = BeautifulSoup(str(node), "html.parser")
    for selector in GOOGLE_REVIEW_TEXT_CLEAN_SELECTORS:
        for noisy in fragment.select(selector):
            noisy.decompose()
    return clean_text(fragment.get_text(" ", strip=True))


def _clean_google_review_text(text: str) -> str:
    cleaned = clean_text(text)
    if not cleaned:
        return ""

    # Strip common UI suffixes that are often concatenated to the review text.
    parts = [clean_text(part) for part in re.split(r"\s{2,}|\s*[·|•]\s*", cleaned) if clean_text(part)]
    if len(parts) > 1:
        kept = []
        for part in parts:
            if GOOGLE_REVIEW_UI_TEXT_RE.match(part):
                continue
            kept.append(part)
        if kept:
            cleaned = clean_text(" ".join(kept))

    # Stop before owner/business response if it was captured together with the review.
    owner_match = GOOGLE_REVIEW_OWNER_RESPONSE_RE.search(cleaned)
    if owner_match and owner_match.start() > 0:
        cleaned = clean_text(cleaned[:owner_match.start()])

    cleaned = re.sub(r"\b(?:More|Less|Read more|Show more|See more)\b$", "", cleaned, flags=re.IGNORECASE).strip()
    return clean_text(cleaned)


def _is_viable_google_review_text(text: str, *, author: str | None, timestamp_text: str | None) -> bool:
    cleaned = clean_text(text)
    if not cleaned:
        return False
    lowered = cleaned.lower()

    if author and lowered == clean_text(author).lower():
        return False
    if timestamp_text and lowered == clean_text(timestamp_text).lower():
        return False
    if GOOGLE_REVIEW_UI_TEXT_RE.match(cleaned):
        return False
    if GOOGLE_REVIEW_OWNER_RESPONSE_RE.match(cleaned):
        return False
    if _looks_like_google_review_noise(cleaned):
        return False
    if looks_like_noise_text(cleaned):
        return False
    if re.search(r"\d+(?:\.\d+)?\s*(?:star|stars|/\s*5)", lowered):
        return False
    if len(cleaned) < 3:
        return False
    return True


def _score_google_review_text_candidate(text: str) -> tuple[int, int, int, int]:
    cleaned = clean_text(text)
    has_sentence_punctuation = 1 if re.search(r"[.!?。！？]", cleaned) else 0
    has_letters_or_cjk = 1 if re.search(r"[A-Za-z\u4e00-\u9fff]", cleaned) else 0
    ui_penalty = 1 if GOOGLE_REVIEW_UI_TEXT_RE.search(cleaned) else 0
    return (
        -ui_penalty,
        has_letters_or_cjk,
        has_sentence_punctuation,
        len(cleaned),
    )


def _looks_like_google_review_comment(text: str, *, rating: int | None) -> bool:
    compact = clean_text(text)
    if not compact:
        return False
    if _looks_like_google_review_noise(compact):
        return False
    if looks_like_comment(compact):
        return True
    # Google reviews can be very short, for example "Good", "Nice", or "Ok".
    # Accept short text only when the card has another strong review signal.
    if rating is not None and re.search(r"[A-Za-z\u4e00-\u9fff]", compact) and len(compact) >= 2:
        return True
    return False


def _extract_google_review_rating(element: Tag) -> int | None:
    for selector in GOOGLE_REVIEW_RATING_SELECTORS:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            label = clean_text(node.get("aria-label") or node.get("title") or node.get_text(" ", strip=True))
            if not label:
                continue
            lowered = label.lower()

            patterns = (
                r"(\d+(?:\.\d+)?)\s*(?:star|stars)\b",
                r"rated\s+(\d+(?:\.\d+)?)\s+out\s+of\s+5",
                r"(\d+(?:\.\d+)?)\s*/\s*5",
                r"(\d+(?:\.\d+)?)\s*颗?星",
            )
            for pattern in patterns:
                match = re.search(pattern, lowered, flags=re.IGNORECASE)
                if not match:
                    continue
                try:
                    value = int(round(float(match.group(1))))
                except ValueError:
                    continue
                if 1 <= value <= 5:
                    return value
    return None


def _extract_google_review_helpful_count(element: Tag) -> int:
    best_score = 0
    seen: set[str] = set()

    for selector in GOOGLE_REVIEW_HELPFUL_SELECTORS:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            values = [
                node.get("aria-label"),
                node.get("title"),
                node.get("data-count"),
                node.get_text(" ", strip=True),
            ]
            for value in values:
                normalized = clean_text(value).lower()
                if not normalized or normalized in seen:
                    continue
                seen.add(normalized)
                score = _parse_helpful_text(value)
                if score is not None:
                    best_score = max(best_score, score)

    return best_score


def _parse_helpful_text(text: str | None) -> int | None:
    lowered = clean_text(text).lower()
    if not lowered:
        return None

    helpful_markers = ("helpful", "like", "有用", "赞")
    if not any(marker in lowered for marker in helpful_markers):
        return None

    # Reject unrelated action strings even when they contain a number.
    unrelated_markers = ("review", "reviews", "photo", "photos", "share", "report", "more")
    if any(marker in lowered for marker in unrelated_markers) and not any(
        marker in lowered for marker in ("helpful", "有用", "赞")
    ):
        return None

    lowered = lowered.replace(",", "").replace("，", "")
    match = re.search(r"(\d+(?:\.\d+)?\s*[kmb]?)", lowered)
    if not match:
        return 0 if lowered in {"helpful", "like", "有用", "赞"} else None

    return parse_compact_number(match.group(1))


def _looks_like_google_review_noise(text: str) -> bool:
    lowered = clean_text(text).lower()
    if not lowered:
        return True
    if "local guide" in lowered and len(lowered.split()) <= 8:
        return True
    if re.search(r"\b\d+\s+reviews?\b", lowered) and len(lowered.split()) <= 6:
        return True
    if "google maps" in lowered and len(lowered) < 80:
        return True
    if GOOGLE_REVIEW_UI_TEXT_RE.match(lowered):
        return True
    if GOOGLE_REVIEW_OWNER_RESPONSE_RE.match(lowered):
        return True
    return False
