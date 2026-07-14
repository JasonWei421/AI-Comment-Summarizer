"""Legacy "Apify assist" generic call path.

Invokes a single Apify Actor (configured via the older
``APIFY_COMMENT_ACTOR_ID`` / ``APIFY_COMMENT_TASK_ID`` settings)
directly, without going through the platform-routing
``comment-router`` actor. Kept as a fallback for sites where the
specialized routed path is disabled or for ad-hoc smoke tests.

For the production path used by :func:`main.analyze` see the
specialized route in :mod:`Scraper.deep.apify.client`.
"""

from __future__ import annotations

import logging
from typing import Any

import requests

from Model.models.schemas import AnalysisCancelledError

from ...config.integration_settings import integration_settings
from ...config.scraper_models import CommentItem
from ...utils.scraper_utils import clean_text, dedupe_comments, normalize_timestamp, parse_compact_number

logger = logging.getLogger(__name__)


def _apify_debug(stage: str, **fields: Any):
    logger.info("[APIFY DEBUG][%s] %s", stage, fields)


def _check_cancelled(cancel_event, stage: str) -> None:
    if cancel_event and cancel_event.is_set():
        _apify_debug("cancelled", checkpoint=stage)
        raise AnalysisCancelledError("Analysis task was cancelled by the user.")


def fetch_comments_via_apify(
    page_url: str,
    platform: str,
    max_comments: int,
    existing_count: int,
    cancel_event=None,
    target_max_comments: int | None = None,
) -> list[CommentItem]:
    """
    Run the legacy single-call Apify assist endpoint.

    `max_comments` here is the *budget for this call* (typically the
    remaining slots after dedupe). `target_max_comments`, when provided,
    is the user's full requested count — used to gate skipping based on
    coverage of the original target rather than coverage of the budget.
    Without it the gate falls back to the legacy absolute-count behavior.
    """
    _check_cancelled(cancel_event, "assist_start")

    absolute_floor = max(1, int(integration_settings.APIFY_ASSIST_TRIGGER_COUNT))
    # Treat `target_max_comments=None` as "caller didn't pass it" and
    # fall back to the budget. The legacy gate (`existing >= floor`) is
    # then recovered when target equals the floor — preserves behavior
    # for any older code path that still calls without the new arg.
    effective_target = int(target_max_comments) if target_max_comments else int(max_comments)
    effective_target = max(0, effective_target)

    coverage_ratio = float(integration_settings.APIFY_ASSIST_SKIP_COVERAGE_RATIO or 0.0)
    coverage_ratio = max(0.0, min(1.0, coverage_ratio))
    relative_threshold = int(effective_target * coverage_ratio)
    skip_threshold = max(absolute_floor, relative_threshold)

    if existing_count >= skip_threshold:
        _apify_debug(
            "skip_threshold_met",
            url=page_url,
            platform=platform,
            existing_count=existing_count,
            absolute_floor=absolute_floor,
            relative_threshold=relative_threshold,
            skip_threshold=skip_threshold,
            target_max_comments=effective_target,
            coverage_ratio=coverage_ratio,
        )
        return []

    if not integration_settings.APIFY_ENABLED:
        _apify_debug("skip_disabled", url=page_url, platform=platform)
        return []

    if not integration_settings.APIFY_API_TOKEN:
        _apify_debug("skip_missing_token", url=page_url, platform=platform)
        return []

    endpoint = _build_apify_endpoint()
    if not endpoint:
        _apify_debug(
            "skip_missing_target",
            url=page_url,
            platform=platform,
            configured_task=integration_settings.APIFY_COMMENT_TASK_ID,
            configured_actor=integration_settings.APIFY_COMMENT_ACTOR_ID,
        )
        return []

    requested_limit = min(max_comments, max(1, int(integration_settings.APIFY_DATASET_LIMIT)))
    params: dict[str, Any] = {
        "token": integration_settings.APIFY_API_TOKEN,
        "format": "json",
        "limit": requested_limit,
    }
    if integration_settings.APIFY_USE_CLEAN_DATASET:
        params["clean"] = "true"
    if integration_settings.APIFY_TIMEOUT_SECONDS:
        params["timeout"] = int(integration_settings.APIFY_TIMEOUT_SECONDS)
    if integration_settings.APIFY_MEMORY_MBYTES:
        params["memory"] = int(integration_settings.APIFY_MEMORY_MBYTES)
    if integration_settings.APIFY_BUILD:
        params["build"] = integration_settings.APIFY_BUILD

    payload = _build_apify_payload(page_url, platform, requested_limit)

    _apify_debug(
        "request_start",
        url=page_url,
        platform=platform,
        existing_count=existing_count,
        requested_limit=requested_limit,
        endpoint=endpoint,
        using_task=bool(integration_settings.APIFY_COMMENT_TASK_ID),
        payload_keys=sorted(payload.keys()),
        query_keys=sorted(params.keys()),
    )

    try:
        _check_cancelled(cancel_event, "assist_before_request")
        response = requests.post(
            endpoint,
            params=params,
            json=payload,
            headers={"Content-Type": "application/json"},
            timeout=max(30, int(integration_settings.APIFY_TIMEOUT_SECONDS) + 15),
        )
        _check_cancelled(cancel_event, "assist_after_request")
    except requests.RequestException as exc:
        _apify_debug(
            "request_exception",
            url=page_url,
            platform=platform,
            error_type=type(exc).__name__,
            error=str(exc),
        )
        return []

    _apify_debug(
        "response_received",
        url=page_url,
        platform=platform,
        status_code=response.status_code,
        content_type=response.headers.get("Content-Type"),
    )

    if response.status_code >= 400:
        _apify_debug(
            "response_error",
            url=page_url,
            platform=platform,
            status_code=response.status_code,
            body_preview=response.text[:300],
        )
        return []

    try:
        dataset_items = response.json()
    except ValueError:
        _apify_debug(
            "response_not_json",
            url=page_url,
            platform=platform,
            body_preview=response.text[:300],
        )
        return []

    _check_cancelled(cancel_event, "assist_before_normalize")
    if not isinstance(dataset_items, list):
        _apify_debug(
            "unexpected_payload_shape",
            url=page_url,
            platform=platform,
            payload_type=type(dataset_items).__name__,
        )
        return []

    flattened_records = _flatten_candidate_records(dataset_items)
    normalized_items = _normalize_apify_records(
        flattened_records,
        platform=platform,
        source_url=page_url,
    )
    _check_cancelled(cancel_event, "assist_after_normalize")

    _apify_debug(
        "normalize_done",
        url=page_url,
        platform=platform,
        dataset_items=len(dataset_items),
        flattened_records=len(flattened_records),
        normalized_comments=len(normalized_items),
        sample=[item.text[:120] for item in normalized_items[:3]],
    )

    return dedupe_comments(normalized_items)[:max_comments]


def _build_apify_endpoint() -> str | None:
    base = integration_settings.APIFY_API_BASE_URL.rstrip("/")
    if integration_settings.APIFY_COMMENT_TASK_ID:
        return f"{base}/actor-tasks/{integration_settings.APIFY_COMMENT_TASK_ID}/run-sync-get-dataset-items"
    if integration_settings.APIFY_COMMENT_ACTOR_ID:
        return f"{base}/acts/{integration_settings.APIFY_COMMENT_ACTOR_ID}/run-sync-get-dataset-items"
    return None


def _build_apify_payload(page_url: str, platform: str, requested_limit: int) -> dict[str, Any]:
    if platform == "LinkedIn":
        return {
            "maxItems": requested_limit,
            "posts": [page_url],
            "scrapeReplies": True,
            "profileScraperMode": "short",
        }

    return {
        "startUrls": [{"url": page_url}],
        "url": page_url,
        "pageUrl": page_url,
        "platform": platform,
        "maxItems": requested_limit,
        "maxComments": requested_limit,
        "maxReviews": requested_limit,
        "includeComments": True,
        "includeReviews": True,
    }


def _flatten_candidate_records(items: list[Any]) -> list[dict[str, Any]]:
    flattened: list[dict[str, Any]] = []

    def visit(node: Any):
        if isinstance(node, list):
            for child in node:
                visit(child)
            return

        if not isinstance(node, dict):
            return

        if _looks_like_comment_record(node):
            flattened.append(node)

        for key in ("comments", "commentThreads", "reviews", "items", "results", "data"):
            child = node.get(key)
            if isinstance(child, (list, dict)):
                visit(child)

    visit(items)
    return flattened


def _looks_like_comment_record(record: dict[str, Any]) -> bool:
    text = _extract_comment_text(record)
    if text:
        return True
    return any(key in record for key in ("comments", "reviews"))


def _extract_comment_text(record: dict[str, Any]) -> str:
    direct_fields = (
        "text",
        "comment",
        "commentText",
        "body",
        "content",
        "reviewText",
        "reviewBody",
        "description",
        "message",
    )
    for field in direct_fields:
        value = record.get(field)
        if isinstance(value, str):
            cleaned = clean_text(value)
            if len(cleaned) >= 8:
                return cleaned

    title_fields = ("title", "headline", "reviewTitle")
    body_fields = ("text", "body", "content", "reviewText", "reviewBody", "description", "message")
    title = ""
    body = ""
    for field in title_fields:
        value = record.get(field)
        if isinstance(value, str):
            title = clean_text(value)
            if title:
                break
    for field in body_fields:
        value = record.get(field)
        if isinstance(value, str):
            body = clean_text(value)
            if body:
                break

    merged = clean_text(" ".join(part for part in (title, body) if part))
    return merged if len(merged) >= 8 else ""


def _normalize_apify_records(
    records: list[dict[str, Any]],
    platform: str,
    source_url: str,
) -> list[CommentItem]:
    normalized: list[CommentItem] = []
    seen: set[tuple[str, str | None]] = set()

    for record in records:
        text = _extract_comment_text(record)
        if len(text) < 8:
            continue

        author = _extract_first_string(record, "author", "userName", "username", "reviewerName", "name")
        timestamp_raw = _extract_first_string(record, "createdAt", "date", "publishedAt", "timestamp", "reviewDate")
        timestamp = normalize_timestamp(timestamp_raw) if timestamp_raw else None
        likes = _extract_first_number(record, "likes", "likeCount", "score", "upvotes", "helpfulVotes", "helpfulCount")
        record_source_url = (
            _extract_first_string(record, "sourceUrl", "pageUrl", "url", "source")
            or source_url
        )

        key = (text.lower(), author or None)
        if key in seen:
            continue
        seen.add(key)

        normalized.append(
            CommentItem(
                text=text,
                likes=likes,
                score=likes,
                timestamp=timestamp,
                user={
                    "display_name": author,
                    "account_age_days": None,
                    "country": None,
                },
                metadata={
                    "platform": platform,
                    "source": "apify_assist",
                    "source_url": record_source_url,
                    "raw_fields": sorted(record.keys())[:20],
                },
            )
        )

    return normalized


def _extract_first_string(record: dict[str, Any], *fields: str) -> str | None:
    for field in fields:
        value = record.get(field)
        if isinstance(value, str):
            cleaned = clean_text(value)
            if cleaned:
                return cleaned
        if isinstance(value, dict):
            nested = _extract_first_string(value, "name", "displayName", "username")
            if nested:
                return nested
    return None


def _extract_first_number(record: dict[str, Any], *fields: str) -> int:
    for field in fields:
        value = record.get(field)
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            return int(value)
        if isinstance(value, str):
            parsed = parse_compact_number(value)
            if parsed is not None:
                return parsed
    return 0
