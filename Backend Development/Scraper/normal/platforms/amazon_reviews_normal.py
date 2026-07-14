"""
Amazon review-specific normal/basic scraping helpers.

This parser supports:
1. Reviews already visible in the current DOM.
2. Product review pages under `/product-reviews/...`.
3. Following "see all reviews" links and pagination in basic mode when enabled.
4. A fallback path that reconstructs review blocks from date anchors when the
   standard review containers are missing or unstable.
"""

from __future__ import annotations

import logging
import re
from collections import deque
from typing import Callable
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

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


def _amazon_debug(stage: str, **fields):
    logger.info("[SCRAPER DEBUG][amazon_%s] %s", stage, fields)

# Matches both the canonical "Reviewed in COUNTRY on DATE" form and the
# country-less variant "Reviewed on DATE" that appears on some legacy or
# country-specific layouts. The COUNTRY group is optional but, when present,
# is captured non-greedily so it doesn't swallow the date.
AMAZON_REVIEW_DATE_RE = re.compile(
    r"reviewed(?:\s+in\s+(?P<country>.+?))?\s+on\s+(?P<date>.+)",
    re.IGNORECASE,
)
AMAZON_REVIEW_URL_ALLOWED_QUERY_KEYS = {"pageNumber", "reviewerType", "sortBy", "ie", "language"}
AMAZON_INLINE_HTML_RE = re.compile(r"<[^>]+>")
AMAZON_IMAGE_TEXT_RE = re.compile(r"(?:<img\b|m\.media-amazon\.com/images|amazon-avatars-global)", re.IGNORECASE)

AMAZON_REVIEW_LIST_ROOT_SELECTORS = (
    "#cm_cr-review_list",
    "#cm_cr-review_list_container",
    "[data-hook='cr-filter-info-review-rating-count']",
    "[data-hook='review-collapsed']",
)

AMAZON_REVIEW_CARD_SELECTORS = (
    "div[data-hook='review']",
    "li[data-hook='review']",
    "article[data-hook='review']",
    "section[data-hook='review']",
    "div[id^='customer_review-']",
    "li[id^='customer_review-']",
    "div[id*='customer_review-']",
    "[data-review-id]",
    "[cel_widget_id^='customer_review-']",
    "div.a-section.review",
    "li.a-section.review",
    "div.a-section.celwidget[id^='customer_review-']",
    "div.a-section.celwidget[data-review-id]",
    "div[class*='review' i][id]",
)


AMAZON_REVIEW_CONTAINERS = (
    "div[data-hook='review']",
    "div.review",
    "div[id^='customer_review-']",
    "div[id*='customer_review-']",
    "[data-review-id]",
    "[cel_widget_id^='customer_review-']",
)

AMAZON_REVIEW_TITLE_SELECTORS = (
    "a[data-hook='review-title'] span",
    "span[data-hook='review-title']",
    ".review-title-content span",
    "a.review-title span",
    "a.review-title",
)

AMAZON_REVIEW_TEXT_SELECTORS = (
    "[data-hook='review-collapsed'] .review-text-content span",
    "[data-hook='review-collapsed'] .review-text-content",
    "[data-hook='review-collapsed'] [data-hook='review-body'] span",
    "[data-hook='review-collapsed'] [data-hook='review-body']",
    "div[data-hook='review-body'] span",
    "div[data-hook='review-body']",
    "span[data-hook='review-body'] span",
    "span[data-hook='review-body']",
    "div[data-hook='review-collapsed'] span",
    "div[data-hook='review-collapsed']",
    "[data-hook='review-collapsed'] span",
    "[data-hook='review-collapsed']",
    ".review-text span",
    ".review-text",
    ".review-text-content span",
    ".review-text-content",
    ".cr-original-review-text",
    ".review-data",
)

AMAZON_REVIEW_AUTHOR_SELECTORS = (
    "span.a-profile-name",
    ".a-profile-content",
)

AMAZON_REVIEW_TIME_SELECTORS = (
    # Amazon's primary, stable hook (dominant on US/UK/EU storefronts).
    "span[data-hook='review-date']",
    # Microdata fallback used by some Amazon-affiliated review widgets and
    # third-party Bazaarvoice mirrors that Amazon embeds for sponsored items.
    "[itemprop='datePublished']",
    "[itemprop='dateCreated']",
    # Semantic <time> tag — present in newer A/B-tested layouts and in the
    # mobile-web rendering. The datetime attribute usually carries an ISO
    # value; we try the attribute first via _select_review_date_text below.
    "time[datetime]",
    "time",
    # Class-based last-resort: covers locale rebrands where data-hook is
    # missing or replaced (observed sporadically on amazon.de / .co.jp).
    "[class*='review-date' i]",
    "[class*='reviewDate' i]",
)

AMAZON_REVIEW_HELPFUL_SELECTORS = (
    "span[data-hook='helpful-vote-statement']",
)

AMAZON_REVIEW_RATING_SELECTORS = (
    "i[data-hook='review-star-rating'] span",
    "i[data-hook='cmps-review-star-rating'] span",
    "span.a-icon-alt",
)

AMAZON_REVIEW_VERIFIED_SELECTORS = (
    "span[data-hook='avp-badge']",
    "span.a-size-mini.a-color-state.a-text-bold",
)

AMAZON_MORE_REVIEWS_SELECTORS = (
    "a[data-hook='see-all-reviews-link-foot']",
    "a[href*='/product-reviews/']",
    "a[href*='cm_cr_arp_d_viewopt_srt']",
    "a[href*='cm_cr_dp_d_show_all_btm']",
)

AMAZON_NEXT_PAGE_SELECTORS = (
    "li.a-last a",
    "ul.a-pagination li.a-last a",
    "a[aria-label='Go to next page']",
    "a.s-pagination-next",
)


def scrape_amazon_reviews(
    html: str,
    max_comments: int = 100,
    *,
    page_url: str | None = None,
    fetch_html: Callable[[str], str | None] | None = None,
    follow_review_pages: bool = False,
    max_review_pages: int = 10,
) -> list[CommentItem]:
    if not html or max_comments <= 0:
        return []

    original_page_url = page_url
    normalized_page_url = _normalize_entry_url(page_url) if page_url else None
    target_asin = _extract_asin_from_url(normalized_page_url or original_page_url)

    if not (follow_review_pages and normalized_page_url and fetch_html):
        soup = BeautifulSoup(html, "html.parser")
        comments = _extract_reviews_from_soup(
            soup,
            max_comments=max_comments,
            source_url=original_page_url or normalized_page_url,
        )
        return apply_rank(dedupe_comments(comments)[:max_comments])

    all_comments: list[CommentItem] = []
    visited_urls: set[str] = set()
    queue: deque[tuple[str, str]] = deque()
    pages_processed = 0

    if original_page_url and original_page_url != normalized_page_url:
        queue.append((original_page_url, html))

        # If both URLs canonicalize to the same review page identity (for
        # example, only differing by Amazon's transient nextPageToken), we must
        # keep the current DOM first and avoid enqueueing the normalized copy.
        # Otherwise the normalized page would be marked visited first and the
        # real current-page HTML would be skipped, dropping comments that are
        # already present in the DOM.
        if _canonicalize_url(original_page_url) != _canonicalize_url(normalized_page_url):
            try:
                canonical_html = fetch_html(normalized_page_url)
            except Exception:
                canonical_html = None

            if canonical_html and not _looks_like_amazon_bot_block(canonical_html):
                queue.append((normalized_page_url, canonical_html))
            else:
                queue.append((normalized_page_url, ""))
    else:
        queue.append((normalized_page_url, html))

    while queue and pages_processed < max_review_pages and len(all_comments) < max_comments:
        current_url, current_html = queue.popleft()
        normalized_current_url = _canonicalize_url(current_url)

        if normalized_current_url in visited_urls:
            continue
        visited_urls.add(normalized_current_url)
        pages_processed += 1

        if (not current_html or _looks_like_amazon_bot_block(current_html)) and fetch_html:
            try:
                refreshed_html = fetch_html(current_url)
            except Exception:
                refreshed_html = None
            if refreshed_html:
                current_html = refreshed_html

        if not current_html or _looks_like_amazon_bot_block(current_html):
            _amazon_debug("skip_page", url=current_url, reason="empty_or_bot_block")
            continue

        soup = BeautifulSoup(current_html, "html.parser")
        page_comments = _extract_reviews_from_soup(
            soup,
            max_comments=max_comments - len(all_comments),
            source_url=current_url,
        )

        if not page_comments and fetch_html:
            try:
                refreshed_html = fetch_html(current_url)
            except Exception:
                refreshed_html = None

            if refreshed_html and not _looks_like_amazon_bot_block(refreshed_html):
                refreshed_soup = BeautifulSoup(refreshed_html, "html.parser")
                refreshed_comments = _extract_reviews_from_soup(
                    refreshed_soup,
                    max_comments=max_comments - len(all_comments),
                    source_url=current_url,
                )
                if refreshed_comments:
                    _amazon_debug("recovered_after_refetch", url=current_url, count=len(refreshed_comments))
                    page_comments = refreshed_comments
                    current_html = refreshed_html
                    soup = BeautifulSoup(current_html, "html.parser")

        if page_comments:
            all_comments.extend(page_comments)

        if len(all_comments) >= max_comments:
            break

        for next_url in _discover_follow_up_urls(soup, current_url, target_asin=target_asin):
            canonical_next = _canonicalize_url(next_url)
            if canonical_next in visited_urls:
                continue

            try:
                next_html = fetch_html(next_url)
            except Exception:
                next_html = None

            if not next_html or _looks_like_amazon_bot_block(next_html):
                continue

            queue.append((next_url, next_html))

    return apply_rank(dedupe_comments(all_comments)[:max_comments])


def _extract_reviews_from_soup(
    soup: BeautifulSoup,
    max_comments: int,
    source_url: str | None,
) -> list[CommentItem]:
    comments: list[CommentItem] = []
    standard_candidates = 0
    date_anchor_count = len(soup.find_all(string=AMAZON_REVIEW_DATE_RE))
    review_root_count = len(_find_review_list_roots(soup))

    for element in _iter_unique_review_elements(soup):
        standard_candidates += 1
        if len(comments) >= max_comments:
            break
        comment = _build_comment_from_element(element, source_url=source_url)
        if comment:
            comments.append(comment)

    _amazon_debug(
        "standard_extraction",
        url=source_url,
        candidate_count=standard_candidates,
        parsed_count=len(comments),
        date_anchor_count=date_anchor_count,
        review_root_count=review_root_count,
    )

    should_try_fallback = not comments or (len(comments) <= 1 and date_anchor_count > 1)

    if comments and not should_try_fallback:
        return comments

    fallback_candidates = _find_review_candidates_by_date_anchor(soup)
    _amazon_debug(
        "fallback_extraction",
        url=source_url,
        fallback_candidate_count=len(fallback_candidates),
    )

    fallback_comments: list[CommentItem] = []
    for element in fallback_candidates:
        if len(fallback_comments) >= max_comments:
            break
        comment = _build_comment_from_element(element, source_url=source_url, allow_sparse=True)
        if comment:
            fallback_comments.append(comment)

    if len(fallback_comments) > len(comments):
        _amazon_debug(
            "fallback_selected",
            url=source_url,
            standard_count=len(comments),
            fallback_count=len(fallback_comments),
        )
        return fallback_comments

    return comments


def _iter_unique_review_elements(soup: BeautifulSoup):
    seen: set[str] = set()

    for root in _find_review_list_roots(soup):
        root_key = _get_review_element_key(root)
        if root_key and _matches_review_card(root) and _looks_like_single_review_container(root):
            if root_key not in seen:
                seen.add(root_key)
                yield root

        for selector in AMAZON_REVIEW_CARD_SELECTORS:
            for element in root.select(selector):
                if not isinstance(element, Tag):
                    continue
                if not _looks_like_single_review_container(element):
                    continue

                key = _get_review_element_key(element)
                if key in seen:
                    continue
                seen.add(key)
                yield element

    for selector in AMAZON_REVIEW_CONTAINERS:
        for element in soup.select(selector):
            if not isinstance(element, Tag):
                continue
            if not _looks_like_single_review_container(element):
                continue

            key = _get_review_element_key(element)
            if key in seen:
                continue
            seen.add(key)
            yield element


def _get_review_element_key(element: Tag) -> str:
    return (
        element.get("data-review-id")
        or element.get("id")
        or element.get("cel_widget_id")
        or f"node-{id(element)}"
    )


def _matches_review_card(element: Tag) -> bool:
    tag_name = (element.name or "").lower()
    if tag_name not in {"div", "li", "article", "section"}:
        return False

    attrs_blob = " ".join(
        [
            element.get("data-hook", "") or "",
            element.get("id", "") or "",
            element.get("data-review-id", "") or "",
            element.get("cel_widget_id", "") or "",
            " ".join(element.get("class", [])),
        ]
    ).lower()

    if "customer_review" in attrs_blob:
        return True
    if "data-hook" in attrs_blob and "review" in attrs_blob:
        return True
    if re.search(r"\breview\b", attrs_blob):
        return True

    return False


def _find_review_list_roots(soup: BeautifulSoup) -> list[Tag]:
    roots: list[Tag] = []
    seen: set[int] = set()

    for selector in AMAZON_REVIEW_LIST_ROOT_SELECTORS:
        for node in soup.select(selector):
            if not isinstance(node, Tag):
                continue

            root = _resolve_review_root(node)
            if not root:
                continue

            root_id = id(root)
            if root_id in seen:
                continue
            seen.add(root_id)
            roots.append(root)

    return roots


def _resolve_review_root(node: Tag) -> Tag | None:
    if _looks_like_review_list_root(node):
        return node

    for ancestor in node.parents:
        if not isinstance(ancestor, Tag):
            continue
        if _looks_like_review_list_root(ancestor):
            return ancestor

    return None


def _looks_like_review_list_root(node: Tag) -> bool:
    review_card_count = 0

    for selector in AMAZON_REVIEW_CARD_SELECTORS:
        review_card_count += len(node.select(selector))
        if review_card_count >= 2:
            return True

    date_anchor_count = len(node.find_all(string=AMAZON_REVIEW_DATE_RE))
    return date_anchor_count >= 2


def _looks_like_single_review_container(element: Tag) -> bool:
    date_anchor_count = len(element.find_all(string=AMAZON_REVIEW_DATE_RE))
    if date_anchor_count > 1:
        return False

    title_count = len(
        element.select(
            "a[data-hook='review-title'], span[data-hook='review-title'], .review-title-content, a.review-title"
        )
    )
    if title_count > 3:
        return False

    body_count = len(
        element.select(
            "div[data-hook='review-body'], span[data-hook='review-body'], [data-hook='review-collapsed'], .review-text, .review-text-content, .cr-original-review-text, .review-data"
        )
    )
    if body_count > 8:
        return False

    author_count = len(
        element.select("span.a-profile-name, .a-profile-content")
    )
    if author_count > 1 and date_anchor_count == 0 and title_count == 0 and body_count == 0:
        return False

    signal_count = 0
    if date_anchor_count >= 1:
        signal_count += 1
    if title_count >= 1:
        signal_count += 1
    if body_count >= 1:
        signal_count += 1
    if author_count >= 1:
        signal_count += 1

    return signal_count >= 2


def _build_comment_from_element(
    element: Tag,
    *,
    source_url: str | None,
    allow_sparse: bool = False,
) -> CommentItem | None:
    review_id = (
        element.get("data-review-id")
        or element.get("id")
        or _derive_comment_id_from_text(element)
    )
    author = _select_first_text(element, AMAZON_REVIEW_AUTHOR_SELECTORS) or _extract_fallback_author(element) or None
    title = _clean_review_title(_select_first_text(element, AMAZON_REVIEW_TITLE_SELECTORS))
    body = _extract_review_body(element, title=title, author=author)

    rating_text = _select_first_text(element, AMAZON_REVIEW_RATING_SELECTORS) or _extract_text_match(
        element,
        r"\d+(?:\.\d+)?\s+out of 5 stars",
    )
    helpful_text = _select_first_text(element, AMAZON_REVIEW_HELPFUL_SELECTORS) or _extract_text_match(
        element,
        r"(?:one|\d[\d,]*(?:\.\d+)?\s*[kmb]?)\s+(?:people|person)\s+found\s+this\s+helpful",
    )
    # Tier 1: pull a value from one of the date selectors. _select_review_date
    # peeks at attributes on <time>/itemprop/data-date nodes first and only
    # falls back to text content when no machine-readable attribute exists,
    # because attributes are usually ISO-clean and never localised.
    time_text = _select_review_date(element) or _extract_text_match(
        element,
        AMAZON_REVIEW_DATE_RE,
    )

    rating = _parse_amazon_rating(rating_text)
    helpful = _parse_amazon_helpful(helpful_text)
    timestamp, review_country = _parse_amazon_date_and_country(time_text)
    if timestamp is None and time_text:
        # Useful breadcrumb: we found *some* date-shaped text but failed to
        # normalise it. This usually means a new locale string we haven't
        # seen yet (e.g. "Bewertet am ..."). Logged at debug level so it
        # doesn't clutter normal output.
        logger.debug(
            "[AMAZON DEBUG] timestamp extraction returned text but normalize failed: %r",
            time_text,
        )
    verified_purchase = _has_verified_purchase(element)
    section_label = _infer_section_label(element)

    text = _merge_review_title_and_body(title, body)
    if not text:
        return None
    if looks_like_noise_text(text):
        return None
    if not allow_sparse and rating is None and not looks_like_comment(text):
        return None
    if allow_sparse and rating is None and len(text) < 20:
        return None

    return CommentItem(
        source_comment_id=review_id,
        text=text,
        timestamp=timestamp,
        likes=helpful,
        score=helpful,
        is_reply=False,
        reply_depth=0,
        user={
            "display_name": author,
            "account_age_days": None,
            "country": review_country,
        },
        metadata={
            "platform": "AmazonReviews",
            "source": "dom",
            "rating": rating,
            "title": title,
            "verified_purchase": verified_purchase,
            "review_country": review_country,
            "section_label": section_label,
            "source_url": source_url,
            "page_type": "all_reviews" if _is_all_reviews_url(source_url) else "product_page",
        },
    )


def _select_review_date(element: Tag) -> str:
    """Specialised picker for review timestamps.

    Behaves like ``_select_first_text(element, AMAZON_REVIEW_TIME_SELECTORS)``
    with one extra step: when the matched node carries a machine-readable
    attribute (``datetime`` on a ``<time>`` element, ``content`` on a
    microdata node, or ``data-iso``-style fallbacks), we return that value
    in preference to the human-readable text. ISO attributes survive
    locale-translated UI surfaces ("Bewertet am ...") that the regex layer
    cannot decode.
    """
    for selector in AMAZON_REVIEW_TIME_SELECTORS:
        node = element.select_one(selector)
        if not node:
            continue
        # Check attributes first — they're typically ISO-formatted by the
        # site author regardless of the visible string.
        for attr in ("datetime", "content", "data-iso", "title"):
            attr_value = node.get(attr) if hasattr(node, "get") else None
            if not attr_value:
                continue
            cleaned = clean_text(attr_value)
            if not cleaned:
                continue
            # Sanity guard: only trust attribute values that LOOK like a
            # date (contain a digit). This rejects stray titles like "Edit".
            if any(ch.isdigit() for ch in cleaned):
                return cleaned
        # Fall back to visible text on the same node.
        text = _extract_text_from_node(node)
        if text:
            return text
    return ""


def _select_first_text(element: Tag, selectors: tuple[str, ...]) -> str:
    for selector in selectors:
        node = element.select_one(selector)
        if node:
            text = _extract_text_from_node(node)
            if text:
                return text
    return ""


def _extract_review_body(element: Tag, *, title: str, author: str | None) -> str:
    title = clean_text(title)
    author = clean_text(author)

    selector_candidates: list[str] = []
    seen_candidates: set[str] = set()
    for selector in AMAZON_REVIEW_TEXT_SELECTORS:
        for node in element.select(selector):
            if not isinstance(node, Tag):
                continue
            text = _extract_text_from_node(node)
            if not _is_viable_review_text(text, title=title, author=author):
                continue
            lowered = text.lower()
            if lowered in seen_candidates:
                continue
            seen_candidates.add(lowered)
            selector_candidates.append(text)

    if selector_candidates:
        return max(selector_candidates, key=_score_review_body_candidate)

    exact_exclusions = {
        title.lower(),
        author.lower(),
        "verified purchase",
        "helpful",
        "report",
    }

    best = ""
    for node in element.select("span, div, p"):
        if not isinstance(node, Tag):
            continue
        text = _extract_text_from_node(node)
        if not text:
            continue

        lowered = text.lower()
        if lowered in exact_exclusions:
            continue
        if lowered.startswith("reviewed in "):
            continue
        if "out of 5 stars" in lowered:
            continue
        if "found this helpful" in lowered:
            continue
        if lowered.startswith("translate"):
            continue
        if not _is_viable_review_text(text, title=title, author=author):
            continue
        if _score_review_body_candidate(text) > _score_review_body_candidate(best):
            best = text

    return best


def _extract_text_from_node(node: Tag) -> str:
    fragment = BeautifulSoup(str(node), "html.parser")
    for noisy in fragment.select(
        "img, picture, video, source, svg, style, script, button, input, textarea, select, [aria-hidden='true']"
    ):
        noisy.decompose()

    text = clean_text(fragment.get_text(" ", strip=True))
    if not text:
        return ""

    text = AMAZON_INLINE_HTML_RE.sub(" ", text)
    text = clean_text(text)
    return text


def _is_viable_review_text(text: str, *, title: str, author: str) -> bool:
    cleaned = clean_text(text)
    if not cleaned:
        return False

    lowered = cleaned.lower()

    # Amazon has many legitimate short reviews such as "Great phone",
    # "Works well", or "Very good". These are still valid when the
    # surrounding review card provides rating/date/author signals. Very tiny
    # fragments remain filtered out to avoid keeping UI labels.
    if len(cleaned) < 4:
        return False
    if lowered == title.lower() or lowered == author.lower():
        return False
    if lowered.startswith("reviewed in "):
        return False
    if "out of 5 stars" in lowered:
        return False
    if "found this helpful" in lowered:
        return False
    if lowered.startswith("translate"):
        return False
    if AMAZON_IMAGE_TEXT_RE.search(cleaned):
        return False
    if "<img" in lowered or "src=" in lowered:
        return False
    if looks_like_noise_text(cleaned):
        return False
    return True


def _score_review_body_candidate(text: str) -> tuple[int, int, int]:
    cleaned = clean_text(text)
    lowered = cleaned.lower()
    has_sentence_punctuation = 1 if re.search(r"[.!?\u3002\uff01\uff1f]", cleaned) else 0
    has_html_residue = 1 if "<" in cleaned or "src=" in lowered else 0
    return (
        -has_html_residue,
        has_sentence_punctuation,
        len(cleaned),
    )


def _find_review_candidates_by_date_anchor(soup: BeautifulSoup) -> list[Tag]:
    candidates: list[Tag] = []
    seen: set[int] = set()

    for text_node in soup.find_all(string=AMAZON_REVIEW_DATE_RE):
        parent = text_node.parent
        if not isinstance(parent, Tag):
            continue

        candidate = _find_review_container_from_anchor(parent)
        if not candidate:
            continue

        candidate_id = id(candidate)
        if candidate_id in seen:
            continue
        seen.add(candidate_id)
        candidates.append(candidate)

    if candidates:
        return candidates

    # Product pages often expose compact review cards whose nearest stable
    # container only has the date anchor plus title/body, without the broader
    # "report/helpful" affordances used on full review pages.
    for text_node in soup.find_all(string=AMAZON_REVIEW_DATE_RE):
        parent = text_node.parent
        if not isinstance(parent, Tag):
            continue

        candidate = _find_compact_review_container_from_anchor(parent)
        if not candidate:
            continue

        candidate_id = id(candidate)
        if candidate_id in seen:
            continue
        seen.add(candidate_id)
        candidates.append(candidate)

    return candidates


def _find_review_container_from_anchor(node: Tag) -> Tag | None:
    for ancestor in [node, *node.parents]:
        if not isinstance(ancestor, Tag):
            continue

        text = clean_text(ancestor.get_text(" ", strip=True))
        lowered = text.lower()
        if not text:
            continue
        if len(text) < 40:
            continue
        if len(text) > 2200:
            break
        if "reviewed in " not in lowered:
            continue
        if (
            "out of 5 stars" in lowered
            or "verified purchase" in lowered
            or "found this helpful" in lowered
            or "report" in lowered
        ):
            date_anchor_count = len(ancestor.find_all(string=AMAZON_REVIEW_DATE_RE))
            if date_anchor_count > 1:
                continue

            title_count = len(
                ancestor.select(
                    "a[data-hook='review-title'], span[data-hook='review-title'], .review-title-content, a.review-title"
                )
            )
            if title_count > 1:
                continue

            body_count = len(
                ancestor.select(
                    "div[data-hook='review-body'], span[data-hook='review-body'], [data-hook='review-collapsed'], .review-text, .review-text-content"
                )
            )
            if body_count > 1:
                continue

            return ancestor

    return None


def _find_compact_review_container_from_anchor(node: Tag) -> Tag | None:
    for ancestor in [node, *node.parents]:
        if not isinstance(ancestor, Tag):
            continue

        text = clean_text(ancestor.get_text(" ", strip=True))
        lowered = text.lower()
        if not text:
            continue
        if len(text) < 60:
            continue
        if len(text) > 1800:
            break

        date_anchor_count = len(ancestor.find_all(string=AMAZON_REVIEW_DATE_RE))
        if date_anchor_count != 1:
            continue

        title_count = len(
            ancestor.select(
                "a[data-hook='review-title'], span[data-hook='review-title'], .review-title-content, a.review-title"
            )
        )
        body_count = len(
            ancestor.select(
                "div[data-hook='review-body'], span[data-hook='review-body'], [data-hook='review-collapsed'], .review-text, .review-text-content, .cr-original-review-text, .review-data"
            )
        )
        author_count = len(ancestor.select("span.a-profile-name, .a-profile-content"))

        signal_count = 0
        if "reviewed in " in lowered:
            signal_count += 1
        if title_count >= 1:
            signal_count += 1
        if body_count >= 1:
            signal_count += 1
        if author_count >= 1:
            signal_count += 1
        if "verified purchase" in lowered:
            signal_count += 1

        if signal_count >= 2:
            return ancestor

    return None


def _extract_text_match(element: Tag, pattern: str | re.Pattern[str]) -> str:
    regex = re.compile(pattern, re.IGNORECASE) if isinstance(pattern, str) else pattern
    for raw in element.stripped_strings:
        text = clean_text(raw)
        if text and regex.search(text):
            return text
    return ""


def _extract_fallback_author(element: Tag) -> str:
    for raw in element.stripped_strings:
        text = clean_text(raw)
        if not text:
            continue

        lowered = text.lower()
        if lowered.startswith("reviewed in "):
            break
        if "out of 5 stars" in lowered:
            continue
        if len(text) <= 40 and len(text.split()) <= 5:
            return text

    return ""


def _derive_comment_id_from_text(element: Tag) -> str | None:
    title = _clean_review_title(_select_first_text(element, AMAZON_REVIEW_TITLE_SELECTORS))
    date_text = _select_review_date(element) or _extract_text_match(
        element,
        AMAZON_REVIEW_DATE_RE,
    )
    body = _extract_review_body(element, title=title, author=None)
    parts = [clean_text(part) for part in (title, date_text, body[:120]) if clean_text(part)]
    if not parts:
        return None
    return "|".join(parts)


def _clean_review_title(title: str) -> str:
    title = clean_text(title)
    if not title:
        return ""

    title = re.sub(
        r"^\d+(?:\.\d+)?\s+out of 5 stars\s*",
        "",
        title,
        flags=re.IGNORECASE,
    )
    return clean_text(title)


def _merge_review_title_and_body(title: str, body: str) -> str:
    title = clean_text(title)
    body = clean_text(body)

    if title and body:
        title_norm = title.lower().strip(" .!?,;:-")
        body_norm = body.lower()
        if title_norm and title_norm not in body_norm:
            return clean_text(f"{title}. {body}")
        return body

    return title or body or ""


def _has_verified_purchase(element: Tag) -> bool:
    for selector in AMAZON_REVIEW_VERIFIED_SELECTORS:
        node = element.select_one(selector)
        if node:
            text = clean_text(node.get_text(" ", strip=True)).lower()
            if "verified purchase" in text:
                return True

    raw_text = clean_text(element.get_text(" ", strip=True)).lower()
    return "verified purchase" in raw_text


def _infer_section_label(element: Tag) -> str | None:
    for prev in element.find_all_previous(["h1", "h2", "h3", "h4", "span"], limit=50):
        text = clean_text(prev.get_text(" ", strip=True))
        if not text:
            continue

        lowered = text.lower()
        if (
            lowered.startswith("from ")
            or lowered.startswith("top reviews from ")
            or "reviews from" in lowered
        ):
            return text

    return None


def _discover_follow_up_urls(
    soup: BeautifulSoup,
    current_url: str | None,
    *,
    target_asin: str | None = None,
) -> list[str]:
    if not current_url:
        return []

    urls: list[str] = []

    if not _is_all_reviews_url(current_url):
        urls.extend(_extract_urls_by_selectors(soup, AMAZON_MORE_REVIEWS_SELECTORS, current_url, target_asin=target_asin))

        fallback_all_reviews_url = _build_all_reviews_url_from_product_url(current_url)
        if fallback_all_reviews_url and _matches_target_asin(fallback_all_reviews_url, target_asin):
            urls.append(fallback_all_reviews_url)

    if _is_all_reviews_url(current_url):
        urls.extend(_extract_urls_by_selectors(soup, AMAZON_NEXT_PAGE_SELECTORS, current_url, target_asin=target_asin))

    deduped: list[str] = []
    seen: set[str] = set()
    for url in urls:
        canonical = _canonicalize_url(url)
        if canonical in seen:
            continue
        seen.add(canonical)
        deduped.append(url)

    return deduped


def _normalize_entry_url(url: str) -> str:
    canonical = _canonicalize_url(url)
    if _is_all_reviews_url(canonical):
        return canonical

    fallback_all_reviews_url = _build_all_reviews_url_from_product_url(canonical)
    return _canonicalize_url(fallback_all_reviews_url) if fallback_all_reviews_url else canonical


def _extract_urls_by_selectors(
    soup: BeautifulSoup,
    selectors: tuple[str, ...],
    base_url: str,
    *,
    target_asin: str | None = None,
) -> list[str]:
    urls: list[str] = []

    for selector in selectors:
        for node in soup.select(selector):
            href = node.get("href")
            if not href:
                continue

            full_url = urljoin(base_url, href)
            if _looks_like_amazon_review_url(full_url) and _matches_target_asin(full_url, target_asin):
                urls.append(full_url)

    return urls


def _looks_like_amazon_review_url(url: str) -> bool:
    parsed = urlsplit(url)
    lowered_path = parsed.path.lower()
    if "/product-reviews/" not in lowered_path:
        return False

    query_keys = {k for k, _ in parse_qsl(parsed.query, keep_blank_values=True)}
    if any(key not in AMAZON_REVIEW_URL_ALLOWED_QUERY_KEYS for key in query_keys):
        return False

    lowered_url = url.lower()
    if "sspa_" in lowered_url:
        return False
    if "filterbystar=" in lowered_url:
        return False

    return True


def _is_all_reviews_url(url: str | None) -> bool:
    if not url:
        return False
    lowered = url.lower()
    return "/product-reviews/" in lowered or "cm_cr_arp_d_viewopt" in lowered


def _build_all_reviews_url_from_product_url(product_url: str | None) -> str | None:
    if not product_url:
        return None

    parsed = urlsplit(product_url)
    asin = _extract_asin_from_url(product_url)
    if not asin:
        return None

    return f"{parsed.scheme}://{parsed.netloc}/product-reviews/{asin}/?reviewerType=all_reviews"


def _extract_asin_from_url(url: str | None) -> str | None:
    if not url:
        return None

    parsed = urlsplit(url)
    asin_match = re.search(
        r"/(?:dp|gp/product|product-reviews)/([A-Z0-9]{10})(?:[/?]|$)",
        parsed.path,
        flags=re.IGNORECASE,
    )
    if not asin_match:
        return None
    return asin_match.group(1).upper()


def _matches_target_asin(url: str, target_asin: str | None) -> bool:
    if not target_asin:
        return True
    extracted = _extract_asin_from_url(url)
    return extracted == target_asin


def _canonicalize_url(url: str) -> str:
    parsed = urlsplit(url)

    filtered_query = []
    for k, v in parse_qsl(parsed.query, keep_blank_values=True):
        if k.lower() in {"ref", "psc"}:
            continue
        if k not in AMAZON_REVIEW_URL_ALLOWED_QUERY_KEYS:
            continue
        filtered_query.append((k, v))

    return urlunsplit((
        parsed.scheme.lower(),
        parsed.netloc.lower(),
        parsed.path,
        urlencode(filtered_query),
        "",
    ))


def _looks_like_amazon_bot_block(html: str) -> bool:
    lowered = html.lower()
    return (
        "sorry, we just need to make sure you're not a robot" in lowered
        or "enter the characters you see below" in lowered
        or "/errors/validatecaptcha" in lowered
    )


def _parse_amazon_helpful(text: str) -> int:
    lowered = clean_text(text).lower()
    if not lowered:
        return 0

    if "one person found this helpful" in lowered:
        return 1

    match = re.search(
        r"(\d[\d,]*(?:\.\d+)?\s*[kmb]?)\s+(?:people|person)\s+found\s+this\s+helpful",
        lowered,
    )
    if not match:
        return 0

    raw_number = match.group(1).replace(",", "")
    return parse_compact_number(raw_number) or 0


def _parse_amazon_rating(text: str) -> int | None:
    lowered = clean_text(text).lower()
    if not lowered:
        return None

    match = re.search(r"(\d+(?:\.\d+)?)\s+out of 5 stars", lowered)
    if not match:
        return None

    try:
        return int(round(float(match.group(1))))
    except ValueError:
        return None


def _parse_amazon_date_and_country(text: str) -> tuple[str | None, str | None]:
    raw = clean_text(text)
    if not raw:
        return None, None

    # Reuse the pre-compiled module-level pattern so any future tweaks (e.g.
    # adding a localised "Bewertet in DEUTSCHLAND am DATE" variant) only need
    # to happen in one place.
    match = AMAZON_REVIEW_DATE_RE.search(raw)
    if match:
        country = clean_text(match.group("country") or "")
        date_part = clean_text(match.group("date") or "")
        return (normalize_timestamp(date_part) if date_part else None, country or None)

    # Last-ditch: hand the whole string to normalize_timestamp. Thanks to the
    # dateutil prose-date fallback (Step B), this catches plain "October 5,
    # 2024" emitted by some review widgets without any "Reviewed on" prefix.
    return (normalize_timestamp(raw), None)
