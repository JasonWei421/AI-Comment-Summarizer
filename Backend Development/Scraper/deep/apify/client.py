"""HTTP client for invoking the Apify ``comment-router`` task.

Calls Apify's ``run-sync-get-dataset-items`` endpoint (configured by
``APIFY_TASK_ROUTER`` + ``APIFY_API_TOKEN``) and returns parsed
dataset items to the deep scraper. Handles:

* Per-platform input shaping — Amazon ASIN extraction, Twitter tweet
  ID extraction, etc., so the cloud router receives clean payloads.
* Cooperative cancellation — the synchronous HTTP request is run in
  a thread pool and polled every :data:`APIFY_CANCEL_POLL_INTERVAL_SECONDS`
  for ``cancel_event``; on cancel it raises
  :class:`AnalysisCancelledError`.
* Timeout management — the inner Apify run timeout is taken from
  ``APIFY_TIMEOUT_SECONDS`` with a small request-side margin so a
  cleanly timed-out run surfaces as an Apify error rather than as a
  client-side socket timeout.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
from typing import Any
from urllib.parse import urlparse

import requests

from Model.models.schemas import AnalysisCancelledError

from ...config.integration_settings import integration_settings
from .router import ApifyRoute

logger = logging.getLogger(__name__)

APIFY_DEFAULT_TIMEOUT_SECONDS = 300
# How often to wake up and check `cancel_event` while the synchronous
# Apify run-sync HTTP request is in flight. The request itself blocks
# until the actor finishes server-side; we need a way for user
# cancellation to take effect without waiting for the actor to complete.
APIFY_CANCEL_POLL_INTERVAL_SECONDS = 2.0
_AMAZON_ASIN_PATTERNS = (
    re.compile(r"/(?:dp|gp/product|product-reviews)/([A-Z0-9]{10})(?:[/?#]|$)", re.IGNORECASE),
    re.compile(r"[?&]asin=([A-Z0-9]{10})(?:&|$)", re.IGNORECASE),
)

# `data-slayer~twitter-comments` accepts only {tweetId: str, maxPages: int}.
# Tweet IDs are 18–19 digit snowflakes today; allowing 10–25 leaves headroom
# for future ID-format drift without matching arbitrary numeric segments.
_TWITTER_TWEET_ID_PATTERNS = (
    re.compile(r"/status/(\d{10,25})(?:[/?#]|$)", re.IGNORECASE),
    re.compile(r"/statuses/(\d{10,25})(?:[/?#]|$)", re.IGNORECASE),
    re.compile(r"/i/web/status/(\d{10,25})(?:[/?#]|$)", re.IGNORECASE),
)
# Match cloud-side TWITTER_REPLIES_PER_PAGE_ESTIMATE / TWITTER_MAX_PAGES so
# our client-computed maxPages aligns with the actor's pagination model.
_TWITTER_REPLIES_PER_PAGE_ESTIMATE = 20
_TWITTER_MAX_PAGES = 50


def _apify_debug(stage: str, **fields: Any) -> None:
    logger.info("[APIFY DEBUG][%s] %s", stage, fields)


def _check_cancelled(cancel_event, stage: str) -> None:
    if cancel_event and cancel_event.is_set():
        _apify_debug("cancelled", checkpoint=stage)
        raise AnalysisCancelledError("Analysis task was cancelled by the user.")


def _apify_api_base_url() -> str:
    return integration_settings.APIFY_API_BASE_URL.rstrip("/")


def _get_required_setting(name: str) -> str:
    value = getattr(integration_settings, name, None)
    value = value.strip() if isinstance(value, str) else value
    if not value:
        raise RuntimeError(f"Missing required Apify setting: {name}")
    return value


def _extract_amazon_asin(url: str) -> str | None:
    for pattern in _AMAZON_ASIN_PATTERNS:
        match = pattern.search(url or "")
        if match:
            return match.group(1).upper()
    return None


def _extract_tweet_id(value: str | None) -> str | None:
    """Pull the numeric tweet ID from any of the shapes the upstream
    pipeline can hand us — full URLs (x.com / twitter.com / mobile.* /
    nitter mirrors), URLs with `/photo/N`, query strings, or already-
    numeric IDs. Mirrors the cloud actor's `extract_tweet_id` so client
    and server agree on what counts as extractable.
    """
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None

    # Pure numeric (caller already extracted it upstream).
    if text.isdigit() and 10 <= len(text) <= 25:
        return text

    # Canonical URL paths first — narrowly anchored so a body containing a
    # 19-digit number elsewhere can't shadow the real status segment.
    for pattern in _TWITTER_TWEET_ID_PATTERNS:
        match = pattern.search(text)
        if match:
            return match.group(1)

    # Path-segment fallback for hosts we don't pin (nitter mirrors,
    # archive.org snapshots, etc.). Long-digit only — 10-digit threshold
    # avoids matching 4-digit years or short user IDs that could appear
    # earlier in the path.
    parsed = urlparse(text)
    if parsed.path:
        for segment in parsed.path.split("/"):
            if segment.isdigit() and 15 <= len(segment) <= 25:
                return segment

    return None


def _calculate_twitter_max_pages(max_comments: int) -> int:
    """Page count the actor needs to roughly cover `max_comments` replies.
    Capped at TWITTER_MAX_PAGES so a generous max_comments doesn't burn
    actor minutes paginating empty pages on a thread with few replies.
    """
    pages = math.ceil(max(1, int(max_comments)) / _TWITTER_REPLIES_PER_PAGE_ESTIMATE)
    return max(1, min(_TWITTER_MAX_PAGES, pages))


def _amazon_domain_code(url: str) -> str:
    host = urlparse(url or "").netloc.lower()
    if host.endswith("amazon.com.au"):
        return "com.au"
    if host.endswith("amazon.co.uk"):
        return "co.uk"
    if "amazon." in host:
        return host.split("amazon.", 1)[1].split(":", 1)[0]
    return "com"


def _build_task_input(url: str, platform: str, max_comments: int) -> dict[str, Any]:
    if platform == "LinkedIn":
        return {
            "maxItems": max_comments,
            "posts": [url],
            "scrapeReplies": True,
            "profileScraperMode": "short",
        }

    if platform == "InstagramComments":
        return {
            "platform": "InstagramComments",
            "directUrls": [url],
            "includeNestedComments": True,
            "isNewestComments": False,
            "resultsLimit": max_comments,
            "maxComments": max_comments,
        }

    if platform == "FacebookComments":
        return {
            "maxComments": max_comments,
            "pageUrl": url,
            "platform": "FacebookComments",
            "url": url,
            "startUrls": [{"url": url}],
            "includeComments": True,
            "includeReviews": True,
        }

    if platform == "AgodaReviews":
        return {
            "platform": "AgodaReviews",
            "language": "en",
            "maxReviewsPerHotel": max_comments,
            "maxComments": max_comments,
            "rating": ["all"],
            "hotelUrl": url,
        }

    if platform == "TwitterComments":
        # Actor input contract is strict: {tweetId: str, maxPages: int}.
        # The cloud's _build_twitter_tweet_id additionally scans tweetUrl
        # / url / pageUrl / startUrls so we hand over those as fallbacks
        # too — costs nothing on the wire and lets the actor recover when
        # client-side ID extraction misses (e.g. unusual mirror host).
        tweet_id = _extract_tweet_id(url)
        payload: dict[str, Any] = {
            "platform": "TwitterComments",
            "maxPages": _calculate_twitter_max_pages(max_comments),
            "url": url,
            "tweetUrl": url,
        }
        if tweet_id:
            payload["tweetId"] = tweet_id
        return payload

    payload = {
        "startUrls": [{"url": url}],
        "url": url,
        "pageUrl": url,
        "platform": platform,
        "maxItems": max_comments,
        "maxComments": max_comments,
        "maxReviews": max_comments,
        "includeComments": True,
        "includeReviews": True,
    }
    if platform == "BestBuy":
        payload.update({
            "StartPage": 1,
            "Urls": [url],
            "itemLimit": max_comments,
            "PageSize": 20,
            "proxyConfiguration": {
                "useApifyProxy": True,
                "apifyProxyGroups": ["RESIDENTIAL"],
            },
        })
    # Legacy `platform == "X"` branch removed. Cloud router now routes
    # x.com / twitter.com via the dedicated TwitterComments actor (see
    # the early-return block above) which expects {tweetId, maxPages}
    # rather than the old {tweetsDesired, replies, conversation,
    # startUrls} shape. Keeping the no-op branch here would silently
    # double-build the input dict if a stray "X" route slipped through.
    if platform == "AmazonReviews":
        asin = _extract_amazon_asin(url)
        if asin:
            payload.update({
                "asin": asin,
                "domainCode": _amazon_domain_code(url),
                "sortBy": "recent",
                "maxPages": max(1, math.ceil(max_comments / 10)),
                "filterByStar": "",
                "filterByKeyword": "",
                "reviewerType": "all_reviews",
                "formatType": "current_format",
                "mediaType": "all_contents",
                "input": [
                    {
                        "asin": asin,
                        "domainCode": _amazon_domain_code(url),
                        "sortBy": "recent",
                        "maxPages": max(1, math.ceil(max_comments / 10)),
                        "filterByStar": "",
                        "filterByKeyword": "",
                        "reviewerType": "all_reviews",
                        "formatType": "current_format",
                        "mediaType": "all_contents",
                    }
                ],
            })
    return payload


def _finalize_task_payload(
    *,
    payload: dict[str, Any],
    url: str,
    route: ApifyRoute,
    max_comments: int,
) -> dict[str, Any]:
    finalized = dict(payload)
    platform = route["platform"]
    finalized["platform"] = platform
    finalized["maxComments"] = max_comments

    if platform in {"InstagramComments", "AgodaReviews"}:
        # Instagram/Agoda actors validate their inputs strictly and reject
        # extra url/pageUrl/route* fields, so we keep their early-return.
        # TwitterComments was briefly here too — that turned out to be
        # wrong: the cloud router actor task merges our payload with its
        # SAVED DEFAULT INPUT, so any field we don't set inherits whatever
        # stale value was previously saved (we observed
        # `pageUrl="youtube.com/watch?v=test123"`, `routeMatcher="youtube"`,
        # `routeMode="direct"` leaking from a prior YouTube smoke test).
        # The router then dispatched on the stale routeMatcher and the
        # actual Twitter scrape never ran (run-sync returned 0 items in
        # ~3s). Letting TwitterComments fall through to the standard
        # finalize block writes correct url / pageUrl / routeMode /
        # routeMatcher / routePlatform values that override the stale
        # defaults; the downstream Twitter actor still receives only
        # {tweetId, maxPages} because the cloud router constructs that
        # input itself from `tweetId` (and falls back through
        # url/pageUrl/etc. when needed).
        return finalized

    finalized["url"] = url
    finalized["pageUrl"] = url
    finalized["routeMode"] = route["mode"]
    finalized["routeMatcher"] = route["matcher"]
    finalized["routePlatform"] = platform
    return finalized


def _request_json(
    method: str,
    url: str,
    *,
    token: str,
    timeout: int,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
) -> Any:
    merged_params = {"token": token}
    if params:
        merged_params.update(params)

    response = requests.request(
        method=method,
        url=url,
        params=merged_params,
        json=json_body,
        headers={"Content-Type": "application/json"},
        timeout=timeout,
    )
    response.raise_for_status()
    return response.json()


async def _request_json_async(
    method: str,
    url: str,
    *,
    token: str,
    timeout: int,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
) -> Any:
    return await asyncio.to_thread(
        _request_json,
        method,
        url,
        token=token,
        timeout=timeout,
        params=params,
        json_body=json_body,
    )


async def _run_sync_get_dataset_items(
    task_id: str,
    *,
    token: str,
    payload: dict[str, Any],
    timeout_seconds: int,
    max_comments: int,
    cancel_event=None,
) -> list[dict[str, Any]]:
    """
    POST `/actor-tasks/<task_id>/run-sync-get-dataset-items`.

    Single round-trip: Apify blocks until the actor run completes (or
    server-side timeout) and returns the dataset items in the same
    response. Replaces the prior three-step flow (start run → poll status
    every 3s → fetch dataset), saving the polling latency (≥3s cold start
    + per-poll RTT) on every specialized request.

    Cancellation: `requests.post` runs inside `asyncio.to_thread`, so we
    can't cancel the in-flight HTTP request itself, but we wake up every
    `APIFY_CANCEL_POLL_INTERVAL_SECONDS` to re-check `cancel_event`. On
    cancel, the request is detached (left to drain in its thread; result
    discarded) and `AnalysisCancelledError` is raised — the user observes
    cancellation within ~2s instead of waiting for the actor to finish.
    """
    endpoint = f"{_apify_api_base_url()}/actor-tasks/{task_id}/run-sync-get-dataset-items"
    params: dict[str, Any] = {
        "format": "json",
        "clean": "true",
        "limit": max_comments,
    }
    # Apify honors `timeout` (seconds) on sync endpoints — bound the
    # actor run to roughly the same wall-clock budget the caller asked
    # for. The HTTP-level read timeout below is set slightly higher so
    # the response can come back when the actor hits its own timeout.
    if timeout_seconds:
        params["timeout"] = int(timeout_seconds)

    request_timeout = max(60, int(timeout_seconds) + 30)

    _apify_debug(
        "specialized_run_sync_start",
        endpoint=endpoint,
        payload_keys=sorted(payload.keys()),
        timeout_seconds=timeout_seconds,
        request_timeout=request_timeout,
        requested_limit=max_comments,
    )
    _check_cancelled(cancel_event, "specialized_run_sync_before_request")

    request_task = asyncio.create_task(
        _request_json_async(
            "POST",
            endpoint,
            token=token,
            timeout=request_timeout,
            params=params,
            json_body=payload,
        )
    )

    try:
        while not request_task.done():
            _check_cancelled(cancel_event, "specialized_run_sync_wait")
            # `asyncio.wait` with a timeout does not cancel the inner
            # task — when the timeout elapses we just loop and re-check
            # the cancel event. When the request finishes, the wait
            # returns immediately and we exit the loop.
            await asyncio.wait(
                {request_task},
                timeout=APIFY_CANCEL_POLL_INTERVAL_SECONDS,
            )
    except AnalysisCancelledError:
        # Detach the in-flight thread-bound request; `requests.post`
        # cannot be cancelled mid-flight. The done callback consumes any
        # eventual exception so asyncio doesn't log "Task exception was
        # never retrieved".
        request_task.add_done_callback(lambda _t: _t.exception())
        raise

    items = request_task.result()
    if not isinstance(items, list):
        raise RuntimeError(
            f"Unexpected dataset payload type from Apify run-sync: {type(items).__name__}"
        )

    typed_items = [item for item in items if isinstance(item, dict)]
    _apify_debug(
        "specialized_run_sync_done",
        endpoint=endpoint,
        fetched_count=len(typed_items),
        requested_limit=max_comments,
    )
    return typed_items


async def run_specialized_apify_task(
    url: str,
    route: dict,
    max_comments: int = 100,
    cancel_event=None,
) -> list[dict]:
    if not route:
        raise ValueError("route must be provided")

    typed_route = ApifyRoute(
        mode=str(route["mode"]),
        platform=str(route["platform"]),
        task_env=str(route["task_env"]),
        matcher=str(route["matcher"]),
    )

    token = _get_required_setting("APIFY_API_TOKEN")
    task_id = _get_required_setting(typed_route["task_env"])
    timeout_seconds = max(
        30,
        int(integration_settings.APIFY_TIMEOUT_SECONDS or APIFY_DEFAULT_TIMEOUT_SECONDS),
    )
    payload = _finalize_task_payload(
        payload=_build_task_input(url, typed_route["platform"], max_comments),
        url=url,
        route=typed_route,
        max_comments=max_comments,
    )

    _apify_debug(
        "specialized_request",
        url=url,
        platform=typed_route["platform"],
        task_env=typed_route["task_env"],
        matcher=typed_route["matcher"],
        max_comments=max_comments,
        router_task=True,
    )

    try:
        _check_cancelled(cancel_event, "specialized_request_start")
        return await _run_sync_get_dataset_items(
            task_id,
            token=token,
            payload=payload,
            timeout_seconds=timeout_seconds,
            max_comments=max_comments,
            cancel_event=cancel_event,
        )
    except requests.RequestException as exc:
        raise RuntimeError(
            f"Apify API request failed for platform={typed_route['platform']}, url={url}: {exc}"
        ) from exc
