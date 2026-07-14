"""
BestBuy review-specific normal/basic scraping helpers.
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


def _bestbuy_debug(stage: str, **fields):
    logger.info("[SCRAPER DEBUG][bestbuy_%s] %s", stage, fields)


BESTBUY_REVIEW_CONTAINER_SELECTORS = (
    "li.review-item",
    "div.review-item",
    "div[data-testid*='review' i]",
    "li[data-testid*='review' i]",
    "[data-review-id]",
    "[class*='review-item' i]",
)

BESTBUY_TITLE_SELECTORS = (
    ".review-title",
    "[data-testid*='review-title' i]",
    "h3",
    "h4",
)

BESTBUY_BODY_SELECTORS = (
    ".review-content",
    ".review-text",
    ".ugc-review-body",
    "[data-testid*='review-text' i]",
    "[data-testid*='review-content' i]",
    "p",
)

BESTBUY_AUTHOR_SELECTORS = (
    ".ugc-author",
    ".reviewer-name",
    "[data-testid*='reviewer' i]",
    "[class*='author' i]",
)

BESTBUY_DATE_SELECTORS = (
    ".review-date",
    "[data-testid*='review-date' i]",
    "time",
)

BESTBUY_RATING_SELECTORS = (
    "[aria-label*='stars' i]",
    "[aria-label*='star' i]",
    ".c-ratings-reviews",
    ".rating-stars",
)

BESTBUY_HELPFUL_SELECTORS = (
    "[aria-label*='helpful' i]",
    "[class*='helpful' i]",
)

BESTBUY_NOISE = (
    "verified purchaser",
    "would recommend",
    "sweepstakes entry",
    "helpful?",
    "show more",
    "read more",
)

_BESTBUY_RATING_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:out of\s*)?5|\b(\d+(?:\.\d+)?)\s*stars?",
    re.IGNORECASE,
)


def scrape_bestbuy_reviews_comments(
    html: str,
    max_comments: int = 100,
    page_url: str | None = None,
) -> list[CommentItem]:
    if not html or max_comments <= 0:
        return []

    soup = BeautifulSoup(html, "html.parser")
    comments: list[CommentItem] = []
    seen: set[str] = set()
    containers = _collect_review_containers(soup)

    for element, selector in containers:
        if len(comments) >= max_comments:
            break

        title = _select_first_text(element, BESTBUY_TITLE_SELECTORS)
        body = _extract_body(element, title=title)
        text = _merge_title_body(title, body)
        if not _looks_like_bestbuy_review_text(text):
            continue

        author = _select_first_text(element, BESTBUY_AUTHOR_SELECTORS) or None
        timestamp_text = _select_first_text(element, BESTBUY_DATE_SELECTORS)
        rating = _extract_rating(element)
        helpful = _extract_helpful(element)
        review_id = clean_text(
            element.get("data-review-id")
            or element.get("id")
            or element.get("data-testid")
            or ""
        ) or None

        key = "|".join(
            part
            for part in (
                review_id or "",
                clean_text(author).lower(),
                clean_text(text).lower(),
                clean_text(timestamp_text).lower(),
            )
            if part
        )
        if key in seen:
            continue
        seen.add(key)

        comments.append(
            CommentItem(
                source_comment_id=review_id,
                text=text,
                timestamp=normalize_timestamp(timestamp_text) if timestamp_text else None,
                likes=helpful,
                score=rating or helpful,
                is_reply=False,
                reply_depth=0,
                user={"display_name": author, "account_age_days": None, "country": None},
                metadata={
                    "platform": "BestBuy",
                    "source": "dom",
                    "selector": selector,
                    "rating": rating,
                    "source_url": page_url,
                },
            )
        )

    ranked = apply_rank(dedupe_comments(comments)[:max_comments])
    _bestbuy_debug(
        "extraction",
        candidate_count=len(containers),
        parsed_count=len(ranked),
        sample=[item.text[:120] for item in ranked[:3]],
    )
    return ranked


def _collect_review_containers(soup: BeautifulSoup) -> list[tuple[Tag, str]]:
    items: list[tuple[Tag, str]] = []
    seen: set[int] = set()
    for selector in BESTBUY_REVIEW_CONTAINER_SELECTORS:
        for node in soup.select(selector):
            if not isinstance(node, Tag):
                continue
            if id(node) in seen:
                continue
            if not _looks_like_single_review(node):
                continue
            seen.add(id(node))
            items.append((node, selector))
    return items


def _looks_like_single_review(element: Tag) -> bool:
    text = clean_text(element.get_text(" ", strip=True))
    if len(text) < 12 or len(text) > 3000:
        return False

    signals = 0
    if _select_first_text(element, BESTBUY_BODY_SELECTORS):
        signals += 1
    if _has_rating_marker(element):
        signals += 1
    if _select_first_text(element, BESTBUY_AUTHOR_SELECTORS):
        signals += 1
    if _select_first_text(element, BESTBUY_DATE_SELECTORS):
        signals += 1
    if element.get("data-review-id"):
        signals += 1
    return signals >= 2


def _select_first_text(element: Tag, selectors: tuple[str, ...]) -> str:
    for selector in selectors:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            text = _extract_node_text(node)
            if text:
                return text
    return ""


def _extract_body(element: Tag, *, title: str = "") -> str:
    title_key = clean_text(title).lower()
    candidates: list[str] = []
    seen: set[str] = set()
    for selector in BESTBUY_BODY_SELECTORS:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            text = _extract_node_text(node)
            lowered = text.lower()
            if not text or lowered in seen or lowered == title_key:
                continue
            if not _looks_like_bestbuy_review_text(text, allow_short=True):
                continue
            seen.add(lowered)
            candidates.append(text)
    return max(candidates, key=len) if candidates else ""


def _extract_node_text(node: Tag) -> str:
    fragment = BeautifulSoup(str(node), "html.parser")
    for noisy in fragment.select("script, style, svg, button, input, textarea, select, [aria-hidden='true']"):
        noisy.decompose()
    return clean_text(fragment.get_text(" ", strip=True))


def _merge_title_body(title: str, body: str) -> str:
    title = clean_text(title)
    body = clean_text(body)
    if title and body and title.lower().strip(" .!?:;") not in body.lower():
        return clean_text(f"{title}. {body}")
    return body or title


def _looks_like_bestbuy_review_text(text: str, *, allow_short: bool = False) -> bool:
    cleaned = clean_text(text)
    lowered = cleaned.lower()
    if not cleaned:
        return False
    if any(noise == lowered or lowered.startswith(noise) for noise in BESTBUY_NOISE):
        return False
    if looks_like_noise_text(cleaned):
        return False
    if looks_like_comment(cleaned):
        return True
    return allow_short and len(cleaned) >= 4 and re.search(r"[A-Za-z0-9\u4e00-\u9fff]", cleaned) is not None


def _extract_rating(element: Tag) -> int | None:
    text_blob = " ".join(
        clean_text(node.get("aria-label") or node.get("title") or node.get_text(" ", strip=True))
        for selector in BESTBUY_RATING_SELECTORS
        for node in element.select(selector)
        if isinstance(node, Tag)
    )
    match = _BESTBUY_RATING_RE.search(text_blob)
    if not match:
        return None
    raw = match.group(1) or match.group(2)
    try:
        value = int(round(float(raw)))
    except ValueError:
        return None
    return value if 1 <= value <= 5 else None


def _has_rating_marker(element: Tag) -> bool:
    """Cheap yes/no probe for the rating signal check.

    _looks_like_single_review only needs to know whether the element exposes a
    parseable rating in the valid [1, 5] range; running the full _extract_rating
    join+regex twice per accepted container (once in the validator, once in the
    main loop) is wasted work. This short-circuits on the first matching node.
    """
    for selector in BESTBUY_RATING_SELECTORS:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            text = clean_text(node.get("aria-label") or node.get("title") or node.get_text(" ", strip=True))
            if not text:
                continue
            match = _BESTBUY_RATING_RE.search(text)
            if not match:
                continue
            raw = match.group(1) or match.group(2)
            try:
                value = int(round(float(raw)))
            except ValueError:
                continue
            if 1 <= value <= 5:
                return True
    return False


def _extract_helpful(element: Tag) -> int:
    best = 0
    for selector in BESTBUY_HELPFUL_SELECTORS:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            text = clean_text(node.get("aria-label") or node.get_text(" ", strip=True))
            if "helpful" not in text.lower():
                continue
            parsed = parse_compact_number(text)
            if parsed is not None:
                best = max(best, parsed)
    return best
