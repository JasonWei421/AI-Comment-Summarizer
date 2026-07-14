"""
PowerReviews direct-API deep-scrape client.

PowerReviews is the second-largest UGC review widget vendor (TheBay, Costco
sections, Petco, Wayfair partial, Shopify mid-tier merchants). Their public
B2C read API requires `apiKey` + `merchant_id` + `page_id` (the retailer's
product SKU), all of which are typically inline in the page either as
`pwr("render", {api_key:"...", merchant_id:"...", page_id:"..."})` or as
`data-pr-*` attributes on the widget mount. The widget loads its data
client-side from `display.powerreviews.com` / `readservices-b2c.powerreviews.com`,
which we replicate here directly.

Endpoint:
  GET https://readservices-b2c.powerreviews.com/m/<merchant_id>/l/<locale>/product/<page_id>/reviews
      ?apikey=<api_key>&paging.from=<offset>&paging.size=<n>&sort=Newest

Failure modes never raise — every step degrades to `[]` so the caller can
fall through to the next adapter or the existing Playwright path.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import requests

from ...config.scraper_models import DEFAULT_HEADERS
from ...utils.scraper_utils import clean_text


logger = logging.getLogger(__name__)


def _pr_api_debug(stage: str, **fields: Any) -> None:
    logger.info("[PR API DEBUG][%s] %s", stage, fields)


# ─── credential extraction ────────────────────────────────────────────────────

_API_KEY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"""data-pr-api-key\s*=\s*["']([A-Za-z0-9]{20,200})["']""", re.IGNORECASE),
    # PR widget config block: pwr("render", { api_key: "..." })
    re.compile(r"""\bapi_key\s*[:=]\s*["']([A-Za-z0-9]{20,200})["']""", re.IGNORECASE),
    re.compile(r"""\bapiKey\s*[:=]\s*["']([A-Za-z0-9]{20,200})["']"""),
)

_MERCHANT_ID_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"""data-pr-merchant-id\s*=\s*["']([A-Za-z0-9_\-]{1,40})["']""", re.IGNORECASE),
    re.compile(r"""\bmerchant_id\s*[:=]\s*["']([A-Za-z0-9_\-]{1,40})["']""", re.IGNORECASE),
    re.compile(r"""\bmerchantId\s*[:=]\s*["']([A-Za-z0-9_\-]{1,40})["']"""),
)

_PAGE_ID_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"""data-pr-page-id\s*=\s*["']([^"']{1,200})["']""", re.IGNORECASE),
    re.compile(r"""\bpage_id\s*[:=]\s*["']([^"']{1,200})["']""", re.IGNORECASE),
    re.compile(r"""\bpageId\s*[:=]\s*["']([^"']{1,200})["']"""),
)

_LOCALE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"""data-pr-locale\s*=\s*["']([a-zA-Z_\-]{2,10})["']""", re.IGNORECASE),
    re.compile(r"""\blocale\s*[:=]\s*["']([a-zA-Z_\-]{2,10})["']""", re.IGNORECASE),
)

# Cheap pre-filter so non-PR pages don't pay regex cost on multi-MB HTML.
_PR_HTML_HINTS: tuple[str, ...] = (
    "powerreviews",
    "pr-snippet",
    "pr-review",
    "data-pr-",
    "pr-reviewdisplay",
    'pwr("render"',
    "pwr('render'",
    "readservices-b2c.powerreviews",
)


@dataclass(frozen=True)
class PowerReviewsCredentials:
    api_key: str
    merchant_id: str
    page_id: str
    locale: str = "en_US"


def detect_powerreviews_credentials(
    raw_html: str | None,
    page_url: str,
) -> PowerReviewsCredentials | None:
    if not raw_html:
        return None
    # Scan the full HTML — review widgets often hydrate well below 200 KB of
    # page chrome on large retail SPAs.
    lowered_html = raw_html.lower()
    if not any(hint in lowered_html for hint in _PR_HTML_HINTS):
        return None

    api_key = _find_first_match(raw_html, _API_KEY_PATTERNS)
    merchant_id = _find_first_match(raw_html, _MERCHANT_ID_PATTERNS)
    page_id = _find_first_match(raw_html, _PAGE_ID_PATTERNS)

    if not (api_key and merchant_id and page_id):
        _pr_api_debug(
            "creds_incomplete",
            url=page_url,
            has_api_key=bool(api_key),
            has_merchant_id=bool(merchant_id),
            has_page_id=bool(page_id),
        )
        return None

    locale = _find_first_match(raw_html, _LOCALE_PATTERNS) or "en_US"
    creds = PowerReviewsCredentials(
        api_key=api_key,
        merchant_id=merchant_id,
        page_id=page_id,
        locale=locale,
    )
    _pr_api_debug(
        "creds_detected",
        url=page_url,
        api_key_preview=api_key[:6] + "...",
        merchant_id=merchant_id,
        page_id=page_id,
        locale=locale,
    )
    return creds


def _find_first_match(text: str, patterns: tuple[re.Pattern[str], ...]) -> str | None:
    for pattern in patterns:
        match = pattern.search(text)
        if match:
            value = match.group(1).strip()
            if value:
                return value
    return None


# ─── API client ───────────────────────────────────────────────────────────────

PR_PAGE_SIZE = 25       # PR API max recommended per request
PR_MAX_PAGES = 20       # 20 × 25 = up to 500 reviews per call
PR_PAGE_TIMEOUT_S = 12.0


def fetch_powerreviews_reviews_via_api(
    credentials: PowerReviewsCredentials,
    *,
    page_url: str,
    max_comments: int,
    cancel_event=None,
) -> list[dict[str, Any]]:
    if max_comments <= 0:
        return []

    endpoint = (
        f"https://readservices-b2c.powerreviews.com/m/{credentials.merchant_id}"
        f"/l/{credentials.locale}/product/{credentials.page_id}/reviews"
    )

    fetched_reviews: list[dict[str, Any]] = []
    page_size = min(PR_PAGE_SIZE, max_comments)

    for page_index in range(PR_MAX_PAGES):
        if cancel_event is not None and cancel_event.is_set():
            _pr_api_debug("cancelled", url=page_url, fetched=len(fetched_reviews))
            break
        if len(fetched_reviews) >= max_comments:
            break

        offset = page_index * PR_PAGE_SIZE
        params = {
            "apikey": credentials.api_key,
            "paging.from": str(offset),
            "paging.size": str(page_size),
            "sort": "Newest",
        }

        try:
            response = requests.get(
                endpoint,
                params=params,
                headers=DEFAULT_HEADERS,
                timeout=PR_PAGE_TIMEOUT_S,
            )
        except requests.RequestException as exc:
            _pr_api_debug(
                "request_error",
                url=page_url,
                page=page_index,
                error_type=type(exc).__name__,
                error=str(exc)[:200],
            )
            break

        if response.status_code != 200:
            _pr_api_debug(
                "non_200",
                url=page_url,
                page=page_index,
                status=response.status_code,
                body_preview=response.text[:300],
            )
            break

        try:
            payload = response.json()
        except ValueError:
            _pr_api_debug("invalid_json", url=page_url, page=page_index)
            break

        page_reviews = _extract_review_objects(payload)
        if not page_reviews:
            _pr_api_debug("page_empty", url=page_url, page=page_index, offset=offset)
            break

        fetched_reviews.extend(page_reviews)
        _pr_api_debug(
            "page_ok",
            url=page_url,
            page=page_index,
            offset=offset,
            review_count=len(page_reviews),
            cumulative=len(fetched_reviews),
        )

        if len(page_reviews) < page_size:
            break

    if not fetched_reviews:
        return []

    normalized = _normalize_reviews(fetched_reviews, page_url=page_url, max_comments=max_comments)
    _pr_api_debug(
        "normalized",
        url=page_url,
        raw_count=len(fetched_reviews),
        normalized_count=len(normalized),
    )
    return normalized


def _extract_review_objects(payload: Any) -> list[dict[str, Any]]:
    """The PR response shape is `{results: [{reviews: [...]}], ...}`."""
    if not isinstance(payload, dict):
        return []
    results = payload.get("results")
    if not isinstance(results, list):
        return []
    out: list[dict[str, Any]] = []
    for block in results:
        if not isinstance(block, dict):
            continue
        reviews = block.get("reviews")
        if isinstance(reviews, list):
            out.extend(r for r in reviews if isinstance(r, dict))
    return out


def _normalize_reviews(
    reviews: list[dict[str, Any]],
    *,
    page_url: str,
    max_comments: int,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for review in reviews:
        details = review.get("details") or {}
        body = clean_text(details.get("comments") or "")
        if len(body) < 30:
            continue
        unique_key = body.lower()[:500]
        if unique_key in seen:
            continue
        seen.add(unique_key)

        out.append(
            {
                "text": body,
                "author": clean_text(details.get("nickname") or "") or None,
                "timestamp": clean_text(details.get("created_date") or "") or None,
                "likes": int(details.get("helpful_votes") or 0),
                "title": clean_text(details.get("headline") or "") or None,
                "sourceUrl": page_url,
                "platform": "Generic",
            }
        )
        if len(out) >= max_comments:
            break
    return out


def try_powerreviews_api(
    *,
    page_url: str,
    raw_html: str | None,
    max_comments: int,
    cancel_event=None,
    result_state: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    # `result_state` is accepted to honor the registry's adapter contract
    # (every adapter takes the same kwargs). PowerReviews doesn't currently
    # surface coverage stats; if/when we want a tooltip breakdown for it,
    # mirror what bazaarvoice_api.py does and write `coverage` into
    # `result_state`. Unused for now.
    _ = result_state
    if max_comments <= 0:
        return []
    creds = detect_powerreviews_credentials(raw_html, page_url)
    if creds is None:
        return []
    try:
        return fetch_powerreviews_reviews_via_api(
            creds,
            page_url=page_url,
            max_comments=max_comments,
            cancel_event=cancel_event,
        )
    except Exception as exc:
        _pr_api_debug(
            "unexpected_error",
            url=page_url,
            error_type=type(exc).__name__,
            error=str(exc)[:200],
        )
        return []
