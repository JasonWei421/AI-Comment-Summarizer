"""
Agoda review-specific normal/basic scraping helpers.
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
)

logger = logging.getLogger(__name__)


def _agoda_debug(stage: str, **fields):
    logger.info("[SCRAPER DEBUG][agoda_%s] %s", stage, fields)


AGODA_REVIEW_CONTAINER_SELECTORS = (
    "[data-review-id]",
    "[data-testid*='review' i]",
    "div.Review-comment",
    "div[class*='Review-comment' i]",
    "div[class*='review-card' i]",
    "div[class*='review-item' i]",
    "li[class*='review' i]",
)

AGODA_TITLE_SELECTORS = (
    "[data-testid*='review-title' i]",
    "[class*='Review-comment-title' i]",
    "[class*='review-title' i]",
    "h3",
    "h4",
)

AGODA_BODY_SELECTORS = (
    "[data-testid*='review-comment' i]",
    "[data-testid*='review-text' i]",
    "[class*='Review-comment-body' i]",
    "[class*='review-text' i]",
    "[class*='review-content' i]",
    "blockquote",
    "p",
)

AGODA_AUTHOR_SELECTORS = (
    "[data-testid*='reviewer' i]",
    "[class*='Review-comment-reviewer' i]",
    "[class*='reviewer' i]",
    "[class*='guest-name' i]",
)

AGODA_DATE_SELECTORS = (
    "[data-testid*='review-date' i]",
    "[class*='review-date' i]",
    "time",
)

AGODA_RATING_SELECTORS = (
    "[data-testid*='review-score' i]",
    "[class*='Review-comment-leftScore' i]",
    "[class*='review-score' i]",
    "[aria-label*='score' i]",
    "[aria-label*='rated' i]",
)

AGODA_REVIEW_DATE_RE = re.compile(
    r"(?:reviewed|stayed)\s+(?:on|in)?\s*[:\-]?\s*([a-z]+\s+\d{4}|\d{1,2}\s+[a-z]+\s+\d{4}|[a-z]+\s+\d{1,2},\s+\d{4})",
    re.IGNORECASE,
)

AGODA_NOISE = (
    "show more",
    "read more",
    "see room deals",
    "property highlights",
    "most helpful reviews",
    "verified reviews",
    "agoda reviews",
)

AGODA_OWNER_RESPONSE_START_RE = re.compile(
    r"(?i)(?:^|[.!?\"'“”‘’]\s*)(?:hi|dear|hello)\s+[A-Z][A-Za-z .'\-]{1,40},?\s+"
    r"(?:(?:thank|thanks)\s+you|we\s+(?:appreciate|are\s+glad|look\s+forward))",
)
AGODA_OWNER_RESPONSE_MARKER_RE = re.compile(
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

_AGODA_RATING_RE = re.compile(r"\b(10(?:\.0)?|[0-9](?:\.[0-9])?)\b")


def scrape_agoda_reviews_comments(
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

        title = _select_first_text(element, AGODA_TITLE_SELECTORS)
        body = _extract_body(element, title=title)
        text = _merge_title_body(title, body)
        if not _looks_like_agoda_review_text(text):
            continue

        author = _select_first_text(element, AGODA_AUTHOR_SELECTORS) or None
        timestamp_raw = _select_first_text(element, AGODA_DATE_SELECTORS) or _extract_date_from_text(element)
        rating = _extract_rating(element)
        review_id = clean_text(element.get("data-review-id") or element.get("id") or "") or None
        key = "|".join(
            part
            for part in (
                review_id or "",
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
                source_comment_id=review_id,
                text=text,
                timestamp=normalize_timestamp(timestamp_raw) if timestamp_raw else None,
                likes=0,
                score=rating or 0,
                is_reply=False,
                reply_depth=0,
                user={"display_name": author, "account_age_days": None, "country": None},
                metadata={
                    "platform": "AgodaReviews",
                    "source": "dom",
                    "selector": selector,
                    "rating": rating,
                    "source_url": page_url,
                },
            )
        )

    ranked = apply_rank(dedupe_comments(comments)[:max_comments])
    _agoda_debug(
        "extraction",
        candidate_count=len(containers),
        parsed_count=len(ranked),
        sample=[item.text[:120] for item in ranked[:3]],
    )
    return ranked


def _collect_review_containers(soup: BeautifulSoup) -> list[tuple[Tag, str]]:
    items: list[tuple[Tag, str]] = []
    seen: set[int] = set()
    for selector in AGODA_REVIEW_CONTAINER_SELECTORS:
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
    if len(text) < 12 or len(text) > 3200:
        return False
    signals = 0
    if _select_first_text(element, AGODA_BODY_SELECTORS):
        signals += 1
    if _has_rating_marker(element):
        signals += 1
    if _select_first_text(element, AGODA_AUTHOR_SELECTORS):
        signals += 1
    if _select_first_text(element, AGODA_DATE_SELECTORS) or AGODA_REVIEW_DATE_RE.search(text):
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
            if text and not _looks_like_noise(text):
                return text
    return ""


def _extract_body(element: Tag, *, title: str) -> str:
    title_key = clean_text(title).lower()
    candidates: list[str] = []
    seen: set[str] = set()
    for selector in AGODA_BODY_SELECTORS:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            text = _strip_owner_response(_extract_node_text(node))
            lowered = text.lower()
            if not text or lowered in seen or lowered == title_key:
                continue
            if not _looks_like_agoda_review_text(text, allow_short=True):
                continue
            seen.add(lowered)
            candidates.append(text)
    return max(candidates, key=len) if candidates else ""


def _extract_node_text(node: Tag) -> str:
    fragment = BeautifulSoup(str(node), "html.parser")
    for noisy in fragment.select("script, style, svg, button, input, textarea, select, [aria-hidden='true']"):
        noisy.decompose()
    return clean_text(fragment.get_text(" ", strip=True))


def _strip_owner_response(text: str) -> str:
    cleaned = clean_text(text)
    starts = [
        match.start()
        for pattern in (AGODA_OWNER_RESPONSE_START_RE, AGODA_OWNER_RESPONSE_MARKER_RE)
        for match in [pattern.search(cleaned)]
        if match
    ]
    if not starts:
        return cleaned
    cut_at = min(starts)
    if cut_at <= 0:
        return ""
    return clean_text(cleaned[:cut_at].rstrip(" .,;:!?-|/\"'“”‘’"))


def _merge_title_body(title: str, body: str) -> str:
    title = clean_text(title)
    body = _strip_owner_response(body)
    if title and body and title.lower().strip(" .!?:;") not in body.lower():
        return clean_text(f"{title}. {body}")
    return body or title


def _looks_like_agoda_review_text(text: str, *, allow_short: bool = False) -> bool:
    cleaned = clean_text(text)
    if not cleaned:
        return False
    if _looks_like_noise(cleaned) or looks_like_noise_text(cleaned):
        return False
    if looks_like_comment(cleaned):
        return True
    return allow_short and len(cleaned) >= 4 and re.search(r"[A-Za-z0-9\u4e00-\u9fff]", cleaned) is not None


def _looks_like_noise(text: str) -> bool:
    lowered = clean_text(text).lower()
    if not lowered or any(phrase in lowered for phrase in AGODA_NOISE):
        return True
    return bool(AGODA_OWNER_RESPONSE_MARKER_RE.search(lowered) and len(lowered) <= 700)


def _extract_date_from_text(element: Tag) -> str:
    text = clean_text(element.get_text(" ", strip=True))
    match = AGODA_REVIEW_DATE_RE.search(text)
    return clean_text(match.group(1)) if match else ""


def _extract_rating(element: Tag) -> float | None:
    candidates: list[str] = []
    for selector in AGODA_RATING_SELECTORS:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            candidates.append(clean_text(node.get("aria-label") or node.get_text(" ", strip=True)))
    candidates.append(clean_text(element.get("aria-label") or ""))
    for text in candidates:
        match = _AGODA_RATING_RE.search(text)
        if not match:
            continue
        try:
            value = float(match.group(1))
        except ValueError:
            continue
        if 1 <= value <= 10:
            return value
    return None


def _has_rating_marker(element: Tag) -> bool:
    """Cheap yes/no probe used by _looks_like_single_review.

    _extract_rating is moderately expensive: it iterates AGODA_RATING_SELECTORS
    over all matched nodes and parses each candidate. The validator only needs
    a yes/no signal, so this short-circuits on the first parseable rating.
    """
    for selector in AGODA_RATING_SELECTORS:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            text = clean_text(node.get("aria-label") or node.get_text(" ", strip=True))
            match = _AGODA_RATING_RE.search(text) if text else None
            if match:
                try:
                    value = float(match.group(1))
                except ValueError:
                    continue
                if 1 <= value <= 10:
                    return True
    aria_text = clean_text(element.get("aria-label") or "")
    if aria_text:
        match = _AGODA_RATING_RE.search(aria_text)
        if match:
            try:
                value = float(match.group(1))
            except ValueError:
                return False
            if 1 <= value <= 10:
                return True
    return False
