"""
Bazaarvoice direct-API deep-scrape client.

Many large retailers (JB Hi-Fi, BestBuy, Bunnings, HomeDepot, Lowe's, Ulta,
Nike, etc.) embed Bazaarvoice's review widget. The widget hydrates client-side,
which means a headless Playwright revisit will often fail to render it (lazy
load, bot detection, geo-gating). But Bazaarvoice's public Conversations API
only requires a `passkey` (per-deployment public token) plus a `ProductId`,
both of which are usually present inline in the page HTML the user's browser
already rendered.

Pipeline:
  1. `detect_bazaarvoice_credentials` regex-extracts `passkey` + `ProductId`
     from raw_html (covers the common embed shapes: BV.configure, data-bv-*,
     PRODUCT_API_KEY constants, JSON-LD).
  2. `fetch_bazaarvoice_reviews_via_api` pages
     `api.bazaarvoice.com/data/reviews.json` (100 per request) until target
     met or BV runs out.
  3. The captured payloads are normalized through the same
     `normalize_bazaarvoice_payload_reviews` helper used by the Playwright
     network listener, so downstream merge / dedupe sees identical shapes.

Failure modes never raise — every step degrades to `[]` so the caller can
fall through to the existing Playwright path unchanged.
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlparse

import requests

from ...config.scraper_models import DEFAULT_HEADERS

# Heavier helpers from the playwright sub-package are imported lazily inside
# `fetch_bazaarvoice_reviews_via_api` — pulling them at module load would
# cascade into `playwright.async_api`, even for callers that only need the
# regex-based credential detection.

logger = logging.getLogger(__name__)


def _bv_api_debug(stage: str, **fields: Any) -> None:
    logger.info("[BV API DEBUG][%s] %s", stage, fields)


# ─── credential extraction ────────────────────────────────────────────────────

# Passkeys are 30–200 char alphanumeric tokens. Common embed locations
# observed across BV retailers:
#   BV.configure("global", { apiKey: "ca5d01..." })
#   <script src="...bvapi.js" data-bv-api-key="ca5d01...">
#   <div data-bv-show="reviews" data-bv-api-key="ca5d01...">
#   bv-rnr-api-key="ca5d01..."
#   passkey: "ca5d01..."
#   PRODUCT_API_KEY = "ca5d01..."
PASSKEY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"""data-bv-api-key\s*=\s*["']([A-Za-z0-9]{20,200})["']""", re.IGNORECASE),
    re.compile(r"""bv-rnr-api-key\s*[:=]\s*["']([A-Za-z0-9]{20,200})["']""", re.IGNORECASE),
    re.compile(r"""\bapi[_-]?key\s*[:=]\s*["']([A-Za-z0-9]{20,200})["']""", re.IGNORECASE),
    re.compile(r"""\bpasskey\s*[:=]\s*["']([A-Za-z0-9]{20,200})["']""", re.IGNORECASE),
    re.compile(r"""PRODUCT_API_KEY\s*[:=]\s*["']([A-Za-z0-9]{20,200})["']"""),
)

# ProductIds are alphanumeric/sku-like, 1–100 chars. Common embeds:
#   <div data-bv-show="reviews" data-bv-product-id="123ABC">
#   <meta itemprop="productID" content="123ABC">
#   <meta property="product:retailer_item_id" content="123ABC">
#   "productId":"123ABC"
PRODUCT_ID_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"""data-bv-product-id\s*=\s*["']([^"']{1,100})["']""", re.IGNORECASE),
    re.compile(r"""bv-product-id\s*[:=]\s*["']([^"']{1,100})["']""", re.IGNORECASE),
    re.compile(
        r"""<meta\s+[^>]*itemprop\s*=\s*["']productID["'][^>]*content\s*=\s*["']([^"']+)["']""",
        re.IGNORECASE,
    ),
    re.compile(
        r"""<meta\s+[^>]*content\s*=\s*["']([^"']+)["'][^>]*itemprop\s*=\s*["']productID["']""",
        re.IGNORECASE,
    ),
    re.compile(
        r"""<meta\s+[^>]*property\s*=\s*["']product:retailer_item_id["'][^>]*content\s*=\s*["']([^"']+)["']""",
        re.IGNORECASE,
    ),
    re.compile(r"""\bproductId\s*[:=]\s*["']([^"']{1,100})["']""", re.IGNORECASE),
)

# Cheap pre-filter so non-BV pages don't pay regex cost on multi-MB HTML.
_BV_HTML_HINTS: tuple[str, ...] = (
    "bazaarvoice",
    "bv-rnr",
    "bv_dom",
    "data-bv-",
    "bv-review",
)


@dataclass(frozen=True)
class BazaarvoiceCredentials:
    passkey: str
    product_id: str


def detect_bazaarvoice_credentials(
    raw_html: str | None,
    page_url: str,
) -> BazaarvoiceCredentials | None:
    """Extract BV passkey + ProductId. Returns None if either is missing.

    Tries inline raw_html first; if the passkey isn't inline (modern bv-rnr
    deployments, e.g. JB Hi-Fi, only reference an external `bv.js` loader)
    falls back to fetching that loader and regex-extracting the passkey from
    its body. Resolved passkeys are cached per-hostname since they're
    per-deployment, not per-product.
    """
    if not raw_html:
        return None

    # Cheap reject: if no BV-related token shows up at all, skip the regex
    # sweep. Scan the full HTML — large retail pages (e.g. Costco at ~2.7 MB)
    # often hydrate the review widget below 200 KB of page chrome / SPA
    # bootstrap. Substring search on multi-MB strings is microsecond-fast.
    lowered_html = raw_html.lower()
    if not any(hint in lowered_html for hint in _BV_HTML_HINTS):
        return None

    product_id = _find_first_match(raw_html, PRODUCT_ID_PATTERNS)
    if not product_id:
        _bv_api_debug("creds_product_id_not_found", url=page_url)
        return None

    passkey = _find_first_match(raw_html, PASSKEY_PATTERNS)
    if not passkey:
        passkey = _resolve_passkey_via_external_script(raw_html, page_url)
        if not passkey:
            _bv_api_debug(
                "creds_passkey_not_found",
                url=page_url,
                has_product_id=True,
            )
            return None

    creds = BazaarvoiceCredentials(passkey=passkey, product_id=product_id)
    _bv_api_debug(
        "creds_detected",
        url=page_url,
        passkey_preview=passkey[:6] + "...",
        passkey_len=len(passkey),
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


# ─── external bv.js fallback ──────────────────────────────────────────────────

# URL pattern for any BV-hosted JS loader. Modern bv-rnr deployments embed
# only a `<script src=".../bv.js">` tag in the page; the apiKey is hardcoded
# inside that bundle, not in inline page HTML.
_BV_SCRIPT_URL_RE = re.compile(
    r"""(https?:)?//[^\s"'<>]*?(?:apps|static|display)\.(?:ugc\.)?bazaarvoice\.com[^\s"'<>]*?\.js""",
    re.IGNORECASE,
)

# Skip URLs that are clearly not the loader (analytics, polyfills) — they
# usually don't carry the apiKey and make us pay an extra HTTP roundtrip.
_BV_SCRIPT_URL_SKIP_HINTS: tuple[str, ...] = (
    "analytics",
    "polyfill",
    "performance",
    "tracker",
)

_BV_SCRIPT_FETCH_TIMEOUT_S = 10.0
_BV_SCRIPT_MAX_FETCHES = 5   # cap total HTTP cost per credential resolution

# URL substrings whose presence in a candidate URL strongly indicates the
# response will contain `passkey:"..."`. Tried before generic candidates to
# minimize wasted fetches. Modern bv-rnr deployments (e.g. JB Hi-Fi) put
# the passkey in `bvapi.js` on `display.ugc.bazaarvoice.com`; the page
# itself only references `bv.js`, which fans out to bvapi.js dynamically.
_BV_SCRIPT_URL_PRIORITY_HINTS: tuple[str, ...] = (
    "/bvapi.js",
    "display.ugc.bazaarvoice.com",
    "/api-config",
)

# Per-deployment passkey cache. BV passkeys are per-client-deployment-zone,
# so the same retailer's product pages reuse the same value — caching by
# hostname avoids refetching `bv.js` on every analyze request.
_passkey_cache: dict[str, str] = {}
_passkey_cache_lock = threading.Lock()


def _resolve_passkey_via_external_script(
    raw_html: str,
    page_url: str,
) -> str | None:
    """Fetch BV deployment scripts and regex-extract the passkey.

    Most pages only inline-reference `bv.js` (a thin loader); the actual
    `passkey:"..."` literal lives in `bvapi.js`, which `bv.js` loads
    dynamically. This function does a depth-1 BFS: fetch the URLs in
    raw_html first, and if none of them carry the passkey, scan their
    bodies for nested BV script URLs and try those too. URLs containing
    `bvapi.js` / `display.ugc.bazaarvoice.com` are tried first since
    they're the canonical passkey home in the modern bv-rnr SDK.
    """
    host = urlparse(page_url).netloc.lower() or "_unknown"

    with _passkey_cache_lock:
        cached = _passkey_cache.get(host)
    if cached:
        _bv_api_debug("passkey_cache_hit", url=page_url, host=host)
        return cached

    initial_urls = _extract_bv_script_urls(raw_html, page_url)
    if not initial_urls:
        _bv_api_debug("bv_script_url_not_found", url=page_url)
        return None

    queue: list[str] = _sort_bv_script_urls(initial_urls)
    visited: set[str] = set()
    fetches = 0
    discovered_via_followup = False

    while queue and fetches < _BV_SCRIPT_MAX_FETCHES:
        script_url = queue.pop(0)
        if script_url in visited:
            continue
        visited.add(script_url)

        try:
            response = requests.get(
                script_url,
                headers=DEFAULT_HEADERS,
                timeout=_BV_SCRIPT_FETCH_TIMEOUT_S,
            )
        except requests.RequestException as exc:
            _bv_api_debug(
                "bv_script_fetch_error",
                url=page_url,
                script_url=script_url,
                error_type=type(exc).__name__,
                error=str(exc)[:200],
            )
            continue

        fetches += 1

        if response.status_code != 200:
            _bv_api_debug(
                "bv_script_non_200",
                url=page_url,
                script_url=script_url,
                status=response.status_code,
            )
            continue

        body = response.text
        passkey = _find_first_match(body, PASSKEY_PATTERNS)
        if passkey:
            _bv_api_debug(
                "bv_script_passkey_found",
                url=page_url,
                script_url=script_url,
                passkey_preview=passkey[:6] + "...",
                passkey_len=len(passkey),
                via_followup=discovered_via_followup,
            )
            with _passkey_cache_lock:
                _passkey_cache[host] = passkey
            return passkey

        # No passkey in this script — fan out to any BV URLs it references
        # (depth-1 only: queued URLs are tried but their bodies aren't
        # re-scanned for further nested links).
        if not discovered_via_followup:
            new_urls = [
                u
                for u in _extract_bv_script_urls(body, script_url)
                if u not in visited and u not in queue
            ]
            if new_urls:
                queue = _sort_bv_script_urls(queue + new_urls)
                discovered_via_followup = True

        _bv_api_debug(
            "bv_script_passkey_absent",
            url=page_url,
            script_url=script_url,
            body_bytes=len(body),
            queued_followup=len(queue),
        )

    return None


def _extract_bv_script_urls(raw_html: str, page_url: str) -> list[str]:
    seen: set[str] = set()
    urls: list[str] = []
    for match in _BV_SCRIPT_URL_RE.finditer(raw_html):
        url = match.group(0)
        if url.startswith("//"):
            url = "https:" + url
        elif not url.startswith("http"):
            url = urljoin(page_url, url)

        lowered = url.lower()
        if any(skip in lowered for skip in _BV_SCRIPT_URL_SKIP_HINTS):
            continue
        if url in seen:
            continue
        seen.add(url)
        urls.append(url)
    return urls


def _sort_bv_script_urls(urls: list[str]) -> list[str]:
    """Stable-sort: prioritized URLs first, original order preserved within tiers."""
    def _priority(url: str) -> int:
        lowered = url.lower()
        for index, hint in enumerate(_BV_SCRIPT_URL_PRIORITY_HINTS):
            if hint in lowered:
                return index
        return len(_BV_SCRIPT_URL_PRIORITY_HINTS)

    return sorted(urls, key=_priority)


# ─── API client ───────────────────────────────────────────────────────────────

BV_API_ENDPOINT = "https://api.bazaarvoice.com/data/reviews.json"
BV_PAGE_SIZE = 100   # BV API max items per request
BV_MAX_PAGES = 10    # 10 × 100 = hard ceiling of 1000 reviews per call
BV_PAGE_TIMEOUT_S = 12.0


def fetch_bazaarvoice_reviews_via_api(
    credentials: BazaarvoiceCredentials,
    *,
    page_url: str,
    max_comments: int,
    cancel_event=None,
    result_state: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Page the BV reviews API and return normalized review dicts."""
    if max_comments <= 0:
        return []

    captured_payloads: list[dict[str, Any]] = []
    fetched_nodes = 0
    page_size = min(BV_PAGE_SIZE, max_comments)

    for page_index in range(BV_MAX_PAGES):
        if cancel_event is not None and cancel_event.is_set():
            _bv_api_debug(
                "cancelled",
                url=page_url,
                fetched_nodes=fetched_nodes,
                page=page_index,
            )
            break
        if fetched_nodes >= max_comments:
            break

        offset = page_index * BV_PAGE_SIZE
        params = {
            "passkey": credentials.passkey,
            "apiversion": "5.5",
            "Filter": f"ProductId:{credentials.product_id}",
            "Limit": str(page_size),
            "Offset": str(offset),
            "Sort": "Helpfulness:desc,SubmissionTime:desc",
            "Include": "Products,Comments",
            "Stats": "Reviews",
        }

        try:
            response = requests.get(
                BV_API_ENDPOINT,
                params=params,
                headers=DEFAULT_HEADERS,
                timeout=BV_PAGE_TIMEOUT_S,
            )
        except requests.RequestException as exc:
            _bv_api_debug(
                "request_error",
                url=page_url,
                page=page_index,
                error_type=type(exc).__name__,
                error=str(exc)[:200],
            )
            break

        if response.status_code != 200:
            # 401/403 typically mean wrong passkey or geo-block — no point retrying.
            _bv_api_debug(
                "non_200",
                url=page_url,
                page=page_index,
                status=response.status_code,
                body_preview=response.text[:300],
            )
            break

        try:
            payload = response.json()
        except ValueError as exc:
            _bv_api_debug(
                "invalid_json",
                url=page_url,
                page=page_index,
                error=str(exc)[:200],
            )
            break

        if isinstance(payload, dict) and payload.get("HasErrors"):
            _bv_api_debug(
                "api_has_errors",
                url=page_url,
                page=page_index,
                errors=payload.get("Errors"),
            )
            break

        review_nodes = _walk_bv_review_nodes(payload)
        if not review_nodes:
            _bv_api_debug(
                "page_empty",
                url=page_url,
                page=page_index,
                offset=offset,
            )
            break

        captured_payloads.append({"url": response.url, "payload": payload})
        fetched_nodes += len(review_nodes)
        _bv_api_debug(
            "page_ok",
            url=page_url,
            page=page_index,
            offset=offset,
            review_node_count=len(review_nodes),
            cumulative=fetched_nodes,
        )

        # BV ran out for this product if it returned fewer than requested.
        if len(review_nodes) < page_size:
            break

    if not captured_payloads:
        return []

    normalized, coverage = _normalize_api_reviews(
        captured_payloads,
        page_url=page_url,
        max_comments=max_comments,
    )
    if result_state is not None and coverage:
        # Surface review-coverage stats so the API response can show users
        # things like "18 with text · 45 rating-only" in a tooltip. Stored
        # alongside other diagnostic flags this strategy already writes
        # (api_authoritative, replaced_seed_source_ids).
        result_state["coverage"] = coverage
    _bv_api_debug(
        "normalized",
        url=page_url,
        raw_node_count=fetched_nodes,
        normalized_count=len(normalized),
        page_count=len(captured_payloads),
        coverage=coverage,
    )
    return normalized


_BV_REVIEW_NODE_KEYS = (
    "ReviewText",
    "UserNickname",
    "Title",
    "SubmissionTime",
    "ReviewId",
    "Id",
)


def _walk_bv_review_nodes(payload: Any) -> list[dict[str, Any]]:
    """Pure JSON walker — collects any dict that looks like a review record.

    Same logic as `Scraper.deep.playwright.bazaarvoice._walk_bv_review_nodes`
    but inlined here so this module doesn't pull the playwright package
    transitively (its `__init__.py` eagerly loads `core.py`, which requires
    the `playwright` lib). API-mode users that don't have playwright
    installed should still be able to use this adapter.
    """
    nodes: list[dict[str, Any]] = []

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            if any(key in value for key in _BV_REVIEW_NODE_KEYS):
                nodes.append(value)
                return
            for nested in value.values():
                walk(nested)
        elif isinstance(value, list):
            for nested in value:
                walk(nested)

    walk(payload)
    return nodes


def _normalize_api_reviews(
    captured_payloads: list[dict[str, Any]],
    *,
    page_url: str,
    max_comments: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Normalize BV API reviews and tally per-vendor coverage stats.

    Differs from `normalize_bazaarvoice_payload_reviews` (which is shared with
    the Playwright network-capture path) in two ways:

    1. **No DOM-text-aware parsing.** That helper assumes review text may have
       author/title/timestamp concatenated into a single string (common when
       BV reviews are extracted via DOM scraping) and runs a regex-driven
       splitter to recover them. BV's JSON API returns each field cleanly
       separated, so the splitter can only over-trim — e.g. a customer text
       containing "I bought this 2 weeks ago and..." would have everything
       before that phrase discarded as a putative title.

    2. **Surface a stable `source_comment_id` matching the DOM seed format.**
       The frontend extension scrapes the same reviews from the rendered DOM
       and tags them `source_comment_id="bv-review-{Id}"`. Echoing that here
       lets scrape_deep collapse the seed copy and the API copy of the same
       review (via the `replaced_seed_source_ids` signal) even though their
       text representations differ wildly.

    Returns `(reviews, coverage)` where `coverage` carries the breakdown the
    UI tooltip renders:
        {
            "total":        int,   # TotalResults from BV API (authoritative)
            "with_text":    int,   # records that produced an analyzable body
            "ratings_only": int,   # records we walked that had no usable text
            "vendor":       "bazaarvoice",
        }
    """
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    ratings_only_count = 0
    cap_hit = False

    for captured in captured_payloads:
        for node in _walk_bv_review_nodes(captured.get("payload")):
            # Discriminate review records from `Includes.Products` (which the
            # walker also matches because it has an `Id`). Only review records
            # carry these BV-specific fields.
            is_review = (
                "IsRatingsOnly" in node
                or "Rating" in node
                or "ReviewText" in node
                or "ReviewId" in node
            )
            if not is_review:
                continue

            body_raw = (
                node.get("ReviewText")
                or node.get("reviewText")
                or node.get("Text")
                or ""
            )
            body = body_raw.strip() if isinstance(body_raw, str) else ""

            title_raw = (
                node.get("Title")
                or node.get("title")
                or node.get("Headline")
                or ""
            )
            title = title_raw.strip() if isinstance(title_raw, str) else ""

            # Many BV reviews are ratings-only (a star rating + optional Title,
            # no body text). On Costco AU's EKO bin, 45 of 63 reviews are this
            # shape. When the title is substantive ("Great quality bin",
            # "Don't recommend"), it still carries sentiment / theme signal
            # for analysis — promote it to the body slot so it's not dropped.
            # When neither body nor title clears the threshold the record is
            # truly empty.
            if len(body) < 30:
                if len(title) >= 10:
                    body = title
                    title_for_field = None
                else:
                    ratings_only_count += 1
                    continue
            else:
                title_for_field = title or None

            unique_key = body.lower()[:500]
            if unique_key in seen:
                continue
            seen.add(unique_key)

            review_id = node.get("Id") or node.get("ReviewId")
            source_comment_id = (
                f"bv-review-{review_id}"
                if isinstance(review_id, (str, int)) and str(review_id).strip()
                else None
            )

            author = (
                node.get("UserNickname")
                or node.get("userNickname")
                or node.get("Author")
                or node.get("author")
                or None
            )
            if isinstance(author, str):
                author = author.strip() or None

            timestamp = (
                node.get("SubmissionTime")
                or node.get("LastModificationTime")
                or node.get("submissionTime")
                or node.get("Date")
                or None
            )
            if isinstance(timestamp, str):
                timestamp = timestamp.strip() or None

            try:
                likes = int(
                    node.get("TotalPositiveFeedbackCount")
                    or node.get("HelpfulVoteCount")
                    or node.get("TotalFeedbackCount")
                    or 0
                )
            except (TypeError, ValueError):
                likes = 0

            out.append(
                {
                    "text": body,
                    "author": author,
                    "timestamp": timestamp,
                    "likes": likes,
                    "title": title_for_field,
                    "sourceUrl": page_url,
                    "platform": "Generic",
                    "source_comment_id": source_comment_id,
                }
            )

            if len(out) >= max_comments:
                cap_hit = True
                break
        if cap_hit:
            break

    # `total` is BV's authoritative count of matching reviews. It's identical
    # across pages of the same query, so taking the max across captured
    # payloads picks up the value even if a later page somehow returns 0.
    total_reported = 0
    for captured in captured_payloads:
        payload = captured.get("payload")
        if isinstance(payload, dict):
            try:
                total_reported = max(total_reported, int(payload.get("TotalResults") or 0))
            except (TypeError, ValueError):
                pass

    walked = len(out) + ratings_only_count
    # If we hit `max_comments` cap before walking everything, BV's
    # TotalResults is more authoritative than our walk count. Otherwise our
    # walk should match it.
    total = max(total_reported, walked)
    # Anything in `total` we didn't classify as `with_text` is, from the
    # user's perspective, "no analyzable text" — either explicitly
    # ratings-only, or unfetched (rare on small products like Costco's 63).
    coverage = {
        "vendor": "bazaarvoice",
        "total": total,
        "with_text": len(out),
        "ratings_only": max(0, total - len(out)),
    }
    return out, coverage


def try_bazaarvoice_api(
    *,
    page_url: str,
    raw_html: str | None,
    max_comments: int,
    cancel_event=None,
    result_state: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Entry point used by scraper_deep.

    Returns review dicts in the same shape `extract_comments_from_page`
    produces, or `[]` when BV credentials weren't found or the API call
    failed. Never raises.

    When `result_state` is provided, the adapter writes a `coverage` key
    summarizing how many reviews actually carry analyzable text vs how
    many are rating-only. The popup tooltip surfaces this so the user can
    see e.g. "18 with text · 45 rating-only" instead of just an
    unexplained "18".
    """
    if max_comments <= 0:
        return []

    creds = detect_bazaarvoice_credentials(raw_html, page_url)
    if creds is None:
        return []

    try:
        return fetch_bazaarvoice_reviews_via_api(
            creds,
            page_url=page_url,
            max_comments=max_comments,
            cancel_event=cancel_event,
            result_state=result_state,
        )
    except Exception as exc:
        _bv_api_debug(
            "unexpected_error",
            url=page_url,
            error_type=type(exc).__name__,
            error=str(exc)[:200],
        )
        return []
