"""
Booking.com review-specific normal/basic scraping helpers.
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


def _booking_debug(stage: str, **fields):
    logger.info("[SCRAPER DEBUG][booking_%s] %s", stage, fields)


BOOKING_REVIEW_CONTAINER_SELECTORS = (
    "div[data-testid='review-card']",
    "li[data-testid='review-card']",
    "article[data-testid='review-card']",
    "div[data-testid='review-item']",
    "[data-review-id]",
)

BOOKING_REVIEW_TITLE_SELECTORS = (
    "[data-testid='review-title']",
    "[class*='review-title' i]",
    "h3",
    "h4",
)

BOOKING_REVIEW_BODY_SELECTORS = (
    "[data-testid='review-text']",
    "[data-testid='review-comment']",
    "[data-testid='review-positive-text']",
    "[data-testid='review-negative-text']",
    "[data-testid='review-pos-overview']",
    "[data-testid='review-neg-overview']",
    "[class*='review-text' i]",
    "[class*='review-comment' i]",
    "blockquote",
    "q",
    "[lang]",
)

BOOKING_REVIEW_SCORE_SELECTORS = (
    "[data-testid='review-score']",
    "[aria-label*='Scored' i]",
    "[class*='review-score' i]",
)

BOOKING_REVIEW_AUTHOR_SELECTORS = (
    "[data-testid='reviewer-name']",
    "[class*='reviewer-name' i]",
    "[class*='reviewer' i] strong",
    "[class*='guest-name' i]",
)

BOOKING_REVIEW_COUNTRY_SELECTORS = (
    "[data-testid='reviewer-country']",
    "[class*='reviewer-country' i]",
    "[class*='guest-country' i]",
)

BOOKING_REVIEW_DATE_RE = re.compile(r"reviewed\s*:\s*([0-9]{1,2}\s+[a-z]+\s+\d{4})", re.IGNORECASE)
BOOKING_REVIEW_STAY_RE = re.compile(r"\b\d+\s+nights?\b", re.IGNORECASE)
BOOKING_REVIEW_ROOM_RE = re.compile(r"\b(room|suite|apartment|studio|villa|double|twin|deluxe|economy|standard)\b", re.IGNORECASE)
BOOKING_REVIEW_TRAVELER_RE = re.compile(
    r"\b(couple|family|families|solo|group|friends|business traveller|business traveler)\b",
    re.IGNORECASE,
)
BOOKING_REVIEW_SCORE_RE = re.compile(r"\b(?:scored\s*)?(10(?:\.0)?|[0-9](?:\.[0-9])?)\b", re.IGNORECASE)
BOOKING_REVIEW_COUNTRY_RE = re.compile(r"^[A-Z][A-Za-z .'\-]{2,40}$")

BOOKING_NOISE_PHRASES = (
    "guest review summary",
    "automated summary",
    "select topics to read reviews",
    "see what guests loved the most",
    "read all reviews",
    "travellers are asking",
    "travelers are asking",
    "was this guest review summary helpful",
    "see availability",
    "show on map",
    "property surroundings",
    "facilities of",
)
BOOKING_OWNER_RESPONSE_START_RE = re.compile(
    r"(?i)(?:^|[.!?\"'“”‘’]\s*)(?:hi|dear|hello)\s+[A-Z][A-Za-z .'\-]{1,40},?\s+"
    r"(?:(?:thank|thanks)\s+you|we\s+(?:appreciate|are\s+glad|look\s+forward))",
)
BOOKING_OWNER_RESPONSE_MARKER_RE = re.compile(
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


def scrape_booking_reviews_comments(html: str, max_comments: int = 100) -> list[CommentItem]:
    soup = BeautifulSoup(html or "", "html.parser")
    comments: list[CommentItem] = []
    seen_keys: set[str] = set()
    containers = _collect_booking_review_containers(soup)

    for element, selector in containers:
        if len(comments) >= max_comments:
            break

        if not _looks_like_booking_review_card(element):
            continue

        title = _extract_booking_title(element)
        body = _extract_booking_body(element, title=title)
        text = _compose_booking_text(title=title, body=body)
        if not text or not looks_like_comment(text) or looks_like_noise_text(text):
            continue
        if _looks_like_booking_noise(text):
            continue

        author = _extract_booking_author(element)
        country = _extract_booking_country(element)
        reviewed_at = _extract_booking_reviewed_at(element)
        rating = _extract_booking_rating(element)
        review_id = clean_text(element.get("data-review-id") or "") or None

        dedupe_key = "|".join(
            filter(
                None,
                [
                    review_id or "",
                    clean_text(author).lower(),
                    clean_text(text).lower(),
                    clean_text(reviewed_at).lower(),
                ],
            )
        )
        if dedupe_key in seen_keys:
            continue
        seen_keys.add(dedupe_key)

        metadata = {
            "platform": "BookingReviews",
            "source": "dom",
            "selector": selector,
            "rating": rating,
        }
        if country:
            metadata["country"] = country

        comments.append(
            CommentItem(
                source_comment_id=review_id,
                text=text,
                timestamp=normalize_timestamp(reviewed_at) if reviewed_at else None,
                likes=0,
                score=rating or 0,
                is_reply=False,
                reply_depth=0,
                user={
                    "display_name": author,
                    "account_age_days": None,
                    "country": country,
                },
                metadata=metadata,
            )
        )

    ranked = apply_rank(dedupe_comments(comments)[:max_comments])
    _booking_debug(
        "extraction",
        candidate_count=len(containers),
        parsed_count=len(ranked),
        sample=[item.text[:120] for item in ranked[:3]],
    )
    return ranked


def _collect_booking_review_containers(soup: BeautifulSoup) -> list[tuple[Tag, str]]:
    items: list[tuple[Tag, str]] = []
    seen: set[int] = set()

    for selector in BOOKING_REVIEW_CONTAINER_SELECTORS:
        for node in soup.select(selector):
            if not isinstance(node, Tag):
                continue
            marker = id(node)
            if marker in seen:
                continue
            seen.add(marker)
            items.append((node, selector))

    return items


def _looks_like_booking_review_card(element: Tag) -> bool:
    text_blob = clean_text(element.get_text(" ", strip=True))
    lowered = text_blob.lower()
    if not text_blob or _looks_like_booking_noise(text_blob):
        return False

    signals = 0
    if BOOKING_REVIEW_DATE_RE.search(text_blob):
        signals += 1
    if BOOKING_REVIEW_STAY_RE.search(text_blob):
        signals += 1
    if BOOKING_REVIEW_ROOM_RE.search(text_blob):
        signals += 1
    if BOOKING_REVIEW_TRAVELER_RE.search(text_blob):
        signals += 1
    if _extract_booking_rating(element) is not None:
        signals += 1
    if _extract_booking_title(element):
        signals += 1
    if _extract_booking_body(element):
        signals += 1

    if "guest review summary" in lowered or "select topics to read reviews" in lowered:
        return False

    return signals >= 2


def _extract_booking_title(element: Tag) -> str:
    candidates: list[str] = []
    seen: set[str] = set()

    for selector in BOOKING_REVIEW_TITLE_SELECTORS:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            text = _strip_owner_response(_normalize_booking_fragment(node.get_text(" ", strip=True)))
            lowered = text.lower()
            if not text or lowered in seen:
                continue
            seen.add(lowered)
            if _looks_like_booking_title_noise(text):
                continue
            candidates.append(text)

    if not candidates:
        return ""

    candidates.sort(key=len, reverse=True)
    return candidates[0]


def _extract_booking_body(element: Tag, *, title: str = "") -> str:
    candidates: list[str] = []
    seen: set[str] = set()
    excluded = {
        clean_text(title).lower(),
        clean_text(_extract_booking_author(element)).lower(),
        clean_text(_extract_booking_country(element)).lower(),
    }

    for selector in BOOKING_REVIEW_BODY_SELECTORS:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            text = _normalize_booking_fragment(node.get_text(" ", strip=True))
            lowered = text.lower()
            if not text or lowered in seen or lowered in excluded:
                continue
            seen.add(lowered)
            if _looks_like_booking_body_noise(text):
                continue
            candidates.append(text)

    if not candidates:
        for line in _extract_booking_lines(element):
            line = _strip_owner_response(line)
            lowered = line.lower()
            if lowered in seen or lowered in excluded:
                continue
            seen.add(lowered)
            if _looks_like_booking_body_noise(line):
                continue
            candidates.append(line)

    if not candidates:
        return ""

    unique_parts: list[str] = []
    for candidate in sorted(candidates, key=len, reverse=True):
        if any(candidate.lower() == existing.lower() or candidate.lower() in existing.lower() for existing in unique_parts):
            continue
        unique_parts.append(candidate)

    return " ".join(unique_parts[:3]).strip()


def _extract_booking_author(element: Tag) -> str | None:
    for selector in BOOKING_REVIEW_AUTHOR_SELECTORS:
        node = element.select_one(selector)
        if not isinstance(node, Tag):
            continue
        text = _normalize_booking_fragment(node.get_text(" ", strip=True))
        if _looks_like_direct_booking_author(text):
            return text

    for line in _extract_booking_lines(element):
        if _looks_like_booking_author(line):
            return line
    return None


def _extract_booking_country(element: Tag) -> str | None:
    for selector in BOOKING_REVIEW_COUNTRY_SELECTORS:
        node = element.select_one(selector)
        if not isinstance(node, Tag):
            continue
        text = _normalize_booking_fragment(node.get_text(" ", strip=True))
        if _looks_like_direct_booking_country(text):
            return text

    lines = _extract_booking_lines(element)
    for line in lines:
        if _looks_like_booking_country(line):
            return line
    return None


def _extract_booking_reviewed_at(element: Tag) -> str | None:
    text_blob = clean_text(element.get_text(" ", strip=True))
    match = BOOKING_REVIEW_DATE_RE.search(text_blob)
    if match:
        return clean_text(match.group(1))
    return None


def _extract_booking_rating(element: Tag) -> float | None:
    best: float | None = None

    for selector in BOOKING_REVIEW_SCORE_SELECTORS:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            parsed = _parse_booking_rating(node.get("aria-label") or "")
            if parsed is None:
                parsed = _parse_booking_rating(node.get_text(" ", strip=True))
            if parsed is not None:
                best = parsed if best is None else max(best, parsed)

    if best is not None:
        return best

    text_blob = clean_text(element.get_text(" ", strip=True))
    return _parse_booking_rating(text_blob)


def _parse_booking_rating(value: str | None) -> float | None:
    text = clean_text(value)
    if not text:
        return None
    match = BOOKING_REVIEW_SCORE_RE.search(text)
    if not match:
        return None
    try:
        rating = float(match.group(1))
    except ValueError:
        return None
    if rating < 1 or rating > 10:
        return None
    return rating


def _compose_booking_text(*, title: str, body: str) -> str:
    parts: list[str] = []
    for part in (title, body):
        cleaned = _strip_owner_response(_normalize_booking_fragment(part))
        if not cleaned:
            continue
        lowered = cleaned.lower()
        if any(lowered == existing.lower() for existing in parts):
            continue
        if any(lowered in existing.lower() for existing in parts):
            continue
        parts.append(cleaned)

    return " ".join(parts).strip()


def _extract_booking_lines(element: Tag) -> list[str]:
    lines: list[str] = []
    seen: set[str] = set()

    for line in element.stripped_strings:
        text = _normalize_booking_fragment(line)
        lowered = text.lower()
        if not text or lowered in seen:
            continue
        seen.add(lowered)
        lines.append(text)

    return lines


def _normalize_booking_fragment(text: str | None) -> str:
    cleaned = clean_text(text or "")
    cleaned = cleaned.strip(" \"“”'‘’")
    return cleaned


def _strip_owner_response(text: str) -> str:
    cleaned = clean_text(text)
    starts = [
        match.start()
        for pattern in (BOOKING_OWNER_RESPONSE_START_RE, BOOKING_OWNER_RESPONSE_MARKER_RE)
        for match in [pattern.search(cleaned)]
        if match
    ]
    if not starts:
        return cleaned
    cut_at = min(starts)
    if cut_at <= 0:
        return ""
    return clean_text(cleaned[:cut_at].rstrip(" .,;:!?-|/\"'“”‘’"))


def _looks_like_booking_noise(text: str) -> bool:
    lowered = clean_text(text).lower()
    if not lowered:
        return True
    if any(phrase in lowered for phrase in BOOKING_NOISE_PHRASES):
        return True
    if BOOKING_OWNER_RESPONSE_MARKER_RE.search(lowered) and len(lowered) <= 700:
        return True
    if lowered in {"read more", "show more", "read all reviews"}:
        return True
    if "ot-preferen" in lowered or "document.addeventlistener" in lowered:
        return True
    return False


def _looks_like_booking_title_noise(text: str) -> bool:
    lowered = clean_text(text).lower()
    if not lowered:
        return True
    if _looks_like_booking_noise(lowered):
        return True
    if BOOKING_REVIEW_DATE_RE.search(lowered):
        return True
    if BOOKING_REVIEW_STAY_RE.search(lowered):
        return True
    if BOOKING_REVIEW_TRAVELER_RE.search(lowered):
        return True
    if lowered.startswith("reviewed:"):
        return True
    if lowered.startswith("scored"):
        return True
    return False


def _looks_like_booking_body_noise(text: str) -> bool:
    lowered = clean_text(text).lower()
    if not lowered:
        return True
    if _looks_like_booking_noise(lowered):
        return True
    if BOOKING_REVIEW_DATE_RE.search(lowered):
        return True
    if BOOKING_REVIEW_STAY_RE.search(lowered):
        return True
    if BOOKING_REVIEW_TRAVELER_RE.search(lowered):
        return True
    if BOOKING_REVIEW_ROOM_RE.search(lowered) and len(lowered.split()) <= 6:
        return True
    if _looks_like_booking_author(text):
        return True
    if _looks_like_booking_country(text):
        return True
    return False


def _looks_like_booking_author(text: str | None) -> bool:
    cleaned = clean_text(text or "")
    if not cleaned:
        return False
    if len(cleaned) > 40:
        return False
    if any(char.isdigit() for char in cleaned):
        return False
    if _looks_like_booking_noise(cleaned):
        return False
    if BOOKING_REVIEW_TRAVELER_RE.search(cleaned) or BOOKING_REVIEW_ROOM_RE.search(cleaned):
        return False
    if len(cleaned.split()) > 4:
        return False
    return cleaned[0].isalpha()


def _looks_like_direct_booking_author(text: str | None) -> bool:
    cleaned = clean_text(text or "")
    if not cleaned:
        return False
    if any(char.isdigit() for char in cleaned):
        return False
    if _looks_like_booking_noise(cleaned):
        return False
    if BOOKING_REVIEW_TRAVELER_RE.search(cleaned) or BOOKING_REVIEW_ROOM_RE.search(cleaned):
        return False
    return len(cleaned) <= 40


def _looks_like_booking_country(text: str | None) -> bool:
    cleaned = clean_text(text or "")
    if not cleaned:
        return False
    if any(char.isdigit() for char in cleaned):
        return False
    if BOOKING_REVIEW_TRAVELER_RE.search(cleaned) or BOOKING_REVIEW_ROOM_RE.search(cleaned):
        return False
    if len(cleaned.split()) > 4:
        return False
    return bool(BOOKING_REVIEW_COUNTRY_RE.fullmatch(cleaned))


def _looks_like_direct_booking_country(text: str | None) -> bool:
    return _looks_like_booking_country(text)
