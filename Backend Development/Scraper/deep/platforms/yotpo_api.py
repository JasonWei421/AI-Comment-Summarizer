"""
Yotpo direct-API deep-scrape client.

Yotpo is the dominant Shopify-ecosystem review widget (DTC brands, mid-sized
e-commerce). The widget mounts via a `<div class="yotpo yotpo-main-widget">`
with `data-app-key` (per-merchant) + `data-product-id` (per-product), and
fetches reviews from `api-cdn.yotpo.com`. Both fields are inline in the
page; no script-following is needed.

Endpoint (v3 storefront, public/no-auth):
  GET https://api-cdn.yotpo.com/v3/storefront/store/<app_key>/product/<product_id>/reviews
      ?page=<n>&perPage=<size>&sortBy=date&sortDirection=desc

Failure modes never raise — every step degrades to `[]` so the caller can
fall through to the next adapter or the existing Playwright path.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

import requests

from ...config.scraper_models import DEFAULT_HEADERS
from ...utils.scraper_utils import clean_text


logger = logging.getLogger(__name__)


def _yotpo_api_debug(stage: str, **fields: Any) -> None:
    logger.info("[YOTPO API DEBUG][%s] %s", stage, fields)


# ─── credential extraction ────────────────────────────────────────────────────

# App keys are 30+ char alphanumeric tokens. Common embeds:
#   <div class="yotpo yotpo-main-widget" data-app-key="..." data-product-id="...">
#   yotpoConfig = { app_key: "...", product_id: "..." }
_APP_KEY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"""data-app-key\s*=\s*["']([A-Za-z0-9]{20,200})["']""", re.IGNORECASE),
    re.compile(r"""\bapp_key\s*[:=]\s*["']([A-Za-z0-9]{20,200})["']""", re.IGNORECASE),
    re.compile(r"""\bappKey\s*[:=]\s*["']([A-Za-z0-9]{20,200})["']"""),
)

# Product IDs are alphanumeric/sku-like, 1-100 chars.
_PRODUCT_ID_PATTERNS: tuple[re.Pattern[str], ...] = (
    # `data-product-id` on the Yotpo widget specifically — must come first
    # since the same attr is used by other vendors with different scopes.
    re.compile(
        r"""<div[^>]+yotpo[^>]+data-product-id\s*=\s*["']([^"']{1,100})["']""",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"""<div[^>]+data-product-id\s*=\s*["']([^"']{1,100})["'][^>]+yotpo""",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(r"""\bproduct_id\s*[:=]\s*["']([^"']{1,100})["']""", re.IGNORECASE),
    re.compile(r"""\bproductId\s*[:=]\s*["']([^"']{1,100})["']"""),
)

# Cheap pre-filter so non-Yotpo pages don't pay regex cost on multi-MB HTML.
_YOTPO_HTML_HINTS: tuple[str, ...] = (
    "yotpo",
    "staticw2.yotpo.com",
    "cdn.yotpo.com",
    "api-cdn.yotpo.com",
    "yotpoconfig",
    "yotpo-main-widget",
)


@dataclass(frozen=True)
class YotpoCredentials:
    app_key: str
    product_id: str


def detect_yotpo_credentials(
    raw_html: str | None,
    page_url: str,
) -> YotpoCredentials | None:
    if not raw_html:
        return None
    # Scan the full HTML — review widgets often hydrate well below 200 KB of
    # page chrome on large retail SPAs.
    lowered_html = raw_html.lower()
    if not any(hint in lowered_html for hint in _YOTPO_HTML_HINTS):
        return None

    app_key = _find_first_match(raw_html, _APP_KEY_PATTERNS)
    product_id = _find_first_match(raw_html, _PRODUCT_ID_PATTERNS)

    if not (app_key and product_id):
        _yotpo_api_debug(
            "creds_incomplete",
            url=page_url,
            has_app_key=bool(app_key),
            has_product_id=bool(product_id),
        )
        return None

    creds = YotpoCredentials(app_key=app_key, product_id=product_id)
    _yotpo_api_debug(
        "creds_detected",
        url=page_url,
        app_key_preview=app_key[:6] + "...",
        product_id=product_id,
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

YOTPO_API_BASE = "https://api-cdn.yotpo.com/v3/storefront/store"
YOTPO_PAGE_SIZE = 50    # v3 storefront supports up to 100 but 50 is gentler
YOTPO_MAX_PAGES = 20    # 20 × 50 = up to 1000 reviews per call
YOTPO_PAGE_TIMEOUT_S = 12.0


def fetch_yotpo_reviews_via_api(
    credentials: YotpoCredentials,
    *,
    page_url: str,
    max_comments: int,
    cancel_event=None,
) -> list[dict[str, Any]]:
    if max_comments <= 0:
        return []

    endpoint = (
        f"{YOTPO_API_BASE}/{credentials.app_key}"
        f"/product/{credentials.product_id}/reviews"
    )

    fetched_reviews: list[dict[str, Any]] = []
    page_size = min(YOTPO_PAGE_SIZE, max_comments)

    for page_index in range(YOTPO_MAX_PAGES):
        if cancel_event is not None and cancel_event.is_set():
            _yotpo_api_debug("cancelled", url=page_url, fetched=len(fetched_reviews))
            break
        if len(fetched_reviews) >= max_comments:
            break

        params = {
            "page": str(page_index + 1),
            "perPage": str(page_size),
            "sortBy": "date",
            "sortDirection": "desc",
        }

        try:
            response = requests.get(
                endpoint,
                params=params,
                headers=DEFAULT_HEADERS,
                timeout=YOTPO_PAGE_TIMEOUT_S,
            )
        except requests.RequestException as exc:
            _yotpo_api_debug(
                "request_error",
                url=page_url,
                page=page_index,
                error_type=type(exc).__name__,
                error=str(exc)[:200],
            )
            break

        if response.status_code != 200:
            _yotpo_api_debug(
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
            _yotpo_api_debug("invalid_json", url=page_url, page=page_index)
            break

        page_reviews = _extract_review_objects(payload)
        if not page_reviews:
            _yotpo_api_debug("page_empty", url=page_url, page=page_index)
            break

        fetched_reviews.extend(page_reviews)
        _yotpo_api_debug(
            "page_ok",
            url=page_url,
            page=page_index,
            review_count=len(page_reviews),
            cumulative=len(fetched_reviews),
        )

        if len(page_reviews) < page_size:
            break

    if not fetched_reviews:
        return []

    normalized = _normalize_reviews(
        fetched_reviews,
        page_url=page_url,
        max_comments=max_comments,
    )
    _yotpo_api_debug(
        "normalized",
        url=page_url,
        raw_count=len(fetched_reviews),
        normalized_count=len(normalized),
    )
    return normalized


def _extract_review_objects(payload: Any) -> list[dict[str, Any]]:
    """v3 storefront returns `{reviews: [...], pagination: {...}}` directly,
    legacy v1 wraps it as `{response: {reviews: [...], pagination: {...}}}`."""
    if not isinstance(payload, dict):
        return []
    container = payload.get("response") if isinstance(payload.get("response"), dict) else payload
    reviews = container.get("reviews")
    if not isinstance(reviews, list):
        return []
    return [r for r in reviews if isinstance(r, dict)]


def _normalize_reviews(
    reviews: list[dict[str, Any]],
    *,
    page_url: str,
    max_comments: int,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for review in reviews:
        body = clean_text(review.get("content") or review.get("review_content") or "")
        if len(body) < 30:
            continue
        unique_key = body.lower()[:500]
        if unique_key in seen:
            continue
        seen.add(unique_key)

        user = review.get("user") or {}
        author = clean_text(
            user.get("display_name")
            if isinstance(user, dict)
            else ""
            or review.get("display_name")
            or review.get("reviewer_display_name")
            or ""
        ) or None

        out.append(
            {
                "text": body,
                "author": author,
                "timestamp": clean_text(review.get("created_at") or "") or None,
                "likes": int(review.get("votes_up") or 0),
                "title": clean_text(review.get("title") or review.get("review_title") or "") or None,
                "sourceUrl": page_url,
                "platform": "Generic",
            }
        )
        if len(out) >= max_comments:
            break
    return out


def try_yotpo_api(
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
    creds = detect_yotpo_credentials(raw_html, page_url)
    if creds is None:
        return []
    try:
        return fetch_yotpo_reviews_via_api(
            creds,
            page_url=page_url,
            max_comments=max_comments,
            cancel_event=cancel_event,
        )
    except Exception as exc:
        _yotpo_api_debug(
            "unexpected_error",
            url=page_url,
            error_type=type(exc).__name__,
            error=str(exc)[:200],
        )
        return []
