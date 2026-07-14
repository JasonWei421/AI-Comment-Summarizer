"""
Trustpilot embedded-widget deep-scrape client.

Trustpilot widgets on a 3rd-party site only render a *summary* (rating + 3-5
reviews) — the full review list lives at
`https://www.trustpilot.com/review/<business-slug>`. Each review page renders
its data as a Next.js `__NEXT_DATA__` JSON blob, which we parse directly.

This is best-effort: Trustpilot occasionally serves Cloudflare interstitials
to non-residential IPs. When that happens, the adapter returns `[]` and the
caller falls through to the next strategy.

Caveat: Trustpilot reviews are *company-level*, not product-level. When this
adapter fires, downstream summaries reflect overall company sentiment rather
than the specific product page the user is viewing. The metadata flag
`trustpilot_scope=company` lets analysis layers note this.

Failure modes never raise — every step degrades to `[]`.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any

import requests

from ...config.scraper_models import DEFAULT_HEADERS
from ...utils.scraper_utils import clean_text


logger = logging.getLogger(__name__)


def _tp_api_debug(stage: str, **fields: Any) -> None:
    logger.info("[TP API DEBUG][%s] %s", stage, fields)


# ─── credential extraction ────────────────────────────────────────────────────

# Match the business slug from a `<a href="https://www.trustpilot.com/review/<slug>">`
# link, which is required to be present inside any official Trustpilot widget.
_BUSINESS_LINK_RE = re.compile(
    r"""https?://(?:[a-z]{2}\.)?(?:www\.)?trustpilot\.com/review/([^"'\s<>?#]+)""",
    re.IGNORECASE,
)

# Cheap pre-filter so non-Trustpilot pages don't pay regex cost.
_TP_HTML_HINTS: tuple[str, ...] = (
    "trustpilot",
    "trustpilot-widget",
    "widget.trustpilot.com",
)


@dataclass(frozen=True)
class TrustpilotCredentials:
    business_slug: str   # e.g., "example.com" or "exampleshop.com"


def detect_trustpilot_credentials(
    raw_html: str | None,
    page_url: str,
) -> TrustpilotCredentials | None:
    if not raw_html:
        return None
    # Scan the full HTML — embedded widgets often appear deep in the page
    # below 200 KB of page chrome on large SPAs.
    lowered_html = raw_html.lower()
    if not any(hint in lowered_html for hint in _TP_HTML_HINTS):
        return None

    match = _BUSINESS_LINK_RE.search(raw_html)
    if not match:
        _tp_api_debug("creds_business_slug_not_found", url=page_url)
        return None

    slug = match.group(1).strip().rstrip("/")
    if not slug:
        return None

    creds = TrustpilotCredentials(business_slug=slug)
    _tp_api_debug("creds_detected", url=page_url, business_slug=slug)
    return creds


# ─── public-page client ───────────────────────────────────────────────────────

TP_REVIEW_PAGE_URL = "https://www.trustpilot.com/review/{slug}"
TP_PAGE_TIMEOUT_S = 12.0
TP_MAX_PAGES = 10        # 20 reviews/page × 10 = up to 200 reviews per call

# `__NEXT_DATA__` is Trustpilot's standard Next.js data injection point; the
# review list is somewhere inside `props.pageProps`. Schema details have
# shifted over time, so we walk the tree looking for objects that look like
# reviews rather than hard-coding a path.
_NEXT_DATA_RE = re.compile(
    r"""<script\s+id=["']__NEXT_DATA__["'][^>]*>(.+?)</script>""",
    re.IGNORECASE | re.DOTALL,
)


def _extract_trustpilot_review_nodes(payload: Any) -> list[dict[str, Any]]:
    """Walk the Next.js page-props tree and collect review-like objects.

    A node is treated as a review iff it has a textual body field plus at
    least one identifying review field (rating / publishedDate / consumer).
    """
    nodes: list[dict[str, Any]] = []

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            text_field = (
                value.get("text")
                or value.get("reviewText")
                or value.get("body")
                or value.get("content")
            )
            has_review_signal = (
                "rating" in value
                or "stars" in value
                or "publishedDate" in value
                or "dates" in value
                or "consumer" in value
            )
            if isinstance(text_field, str) and len(text_field) >= 30 and has_review_signal:
                nodes.append(value)
                return
            for nested in value.values():
                walk(nested)
        elif isinstance(value, list):
            for nested in value:
                walk(nested)

    walk(payload)
    return nodes


def fetch_trustpilot_reviews_via_public_page(
    credentials: TrustpilotCredentials,
    *,
    page_url: str,
    max_comments: int,
    cancel_event=None,
) -> list[dict[str, Any]]:
    if max_comments <= 0:
        return []

    fetched_reviews: list[dict[str, Any]] = []

    for page_index in range(TP_MAX_PAGES):
        if cancel_event is not None and cancel_event.is_set():
            _tp_api_debug("cancelled", url=page_url, fetched=len(fetched_reviews))
            break
        if len(fetched_reviews) >= max_comments:
            break

        target = TP_REVIEW_PAGE_URL.format(slug=credentials.business_slug)
        params = {"page": str(page_index + 1), "sort": "recency"}

        try:
            response = requests.get(
                target,
                params=params,
                headers=DEFAULT_HEADERS,
                timeout=TP_PAGE_TIMEOUT_S,
            )
        except requests.RequestException as exc:
            _tp_api_debug(
                "request_error",
                url=page_url,
                page=page_index,
                error_type=type(exc).__name__,
                error=str(exc)[:200],
            )
            break

        if response.status_code != 200:
            _tp_api_debug(
                "non_200",
                url=page_url,
                page=page_index,
                status=response.status_code,
                body_preview=response.text[:300],
            )
            break

        match = _NEXT_DATA_RE.search(response.text)
        if not match:
            _tp_api_debug("next_data_missing", url=page_url, page=page_index)
            break

        try:
            payload = json.loads(match.group(1))
        except json.JSONDecodeError:
            _tp_api_debug("invalid_json", url=page_url, page=page_index)
            break

        page_reviews = _extract_trustpilot_review_nodes(payload)
        if not page_reviews:
            _tp_api_debug("page_empty", url=page_url, page=page_index)
            break

        fetched_reviews.extend(page_reviews)
        _tp_api_debug(
            "page_ok",
            url=page_url,
            page=page_index,
            review_count=len(page_reviews),
            cumulative=len(fetched_reviews),
        )

    if not fetched_reviews:
        return []

    normalized = _normalize_reviews(
        fetched_reviews,
        page_url=page_url,
        business_slug=credentials.business_slug,
        max_comments=max_comments,
    )
    _tp_api_debug(
        "normalized",
        url=page_url,
        raw_count=len(fetched_reviews),
        normalized_count=len(normalized),
    )
    return normalized


def _normalize_reviews(
    reviews: list[dict[str, Any]],
    *,
    page_url: str,
    business_slug: str,
    max_comments: int,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for review in reviews:
        body = clean_text(
            review.get("text")
            or review.get("reviewText")
            or review.get("body")
            or review.get("content")
            or ""
        )
        if len(body) < 30:
            continue
        unique_key = body.lower()[:500]
        if unique_key in seen:
            continue
        seen.add(unique_key)

        consumer = review.get("consumer")
        if isinstance(consumer, dict):
            author = clean_text(consumer.get("displayName") or consumer.get("display_name") or "") or None
        else:
            author = clean_text(review.get("displayName") or review.get("authorName") or "") or None

        dates = review.get("dates")
        if isinstance(dates, dict):
            timestamp = clean_text(dates.get("publishedDate") or dates.get("experiencedDate") or "") or None
        else:
            timestamp = clean_text(review.get("publishedDate") or review.get("date") or "") or None

        out.append(
            {
                "text": body,
                "author": author,
                "timestamp": timestamp,
                "likes": int(review.get("likes") or review.get("helpful") or 0),
                "title": clean_text(review.get("title") or review.get("headline") or "") or None,
                "sourceUrl": page_url,
                "platform": "Generic",
                # Surface the company-vs-product mismatch to downstream layers.
                "trustpilot_scope": "company",
                "trustpilot_business_slug": business_slug,
            }
        )
        if len(out) >= max_comments:
            break
    return out


def try_trustpilot_api(
    *,
    page_url: str,
    raw_html: str | None,
    max_comments: int,
    cancel_event=None,
    result_state: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    # `result_state` accepted for adapter-contract uniformity. See the note
    # in powerreviews_api.try_powerreviews_api.
    _ = result_state
    if max_comments <= 0:
        return []
    creds = detect_trustpilot_credentials(raw_html, page_url)
    if creds is None:
        return []
    try:
        return fetch_trustpilot_reviews_via_public_page(
            creds,
            page_url=page_url,
            max_comments=max_comments,
            cancel_event=cancel_event,
        )
    except Exception as exc:
        _tp_api_debug(
            "unexpected_error",
            url=page_url,
            error_type=type(exc).__name__,
            error=str(exc)[:200],
        )
        return []
