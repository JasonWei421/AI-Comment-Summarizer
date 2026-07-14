"""FastAPI backend entrypoint for the AI Comment Summarizer.

Exposes two endpoints consumed by the Chrome extension:

* ``POST /api/analyze`` — runs the comment-summarization pipeline.
  Accepts a page URL and (optionally) the raw HTML of the visible
  comment section. Two modes are supported:
    - ``basic`` — parse ``raw_html`` with the normal-mode scraper, then
      run the lightweight summary/sentiment agents.
    - ``deep_comments`` — combine basic-mode results with the deep
      scraper layer (Playwright + Apify-routed store actors) and run
      the full orchestrator (summary + topic / sentiment + context /
      audience + aggregator).
* ``POST /api/cancel`` — cooperatively cancels an in-flight ``task_id``
  via a shared ``threading.Event`` so long-running scraping/LLM work
  exits without waiting for natural completion.

Caching: an in-memory per-URL result cache (``_analysis_cache``,
``CACHE_TTL`` seconds) and a separate basic-comment cache keyed by URL
plus raw-HTML signature speed up repeated calls and short-circuit deep
mode when the cached basic comments already cover the same DOM.
"""

import sys
import asyncio
import threading
import hashlib
import logging
import re
import time
import uuid
from typing import Literal, Any

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from Scraper.generic_scraper import (
    scrape_comments_normal,
    scrape_comments_deep,
    detect_platform,
    inspect_page_comment_readiness,
)
from Scraper.utils.page_analyzability import verify_page_is_analyzable
from Model.agents.basic_summary_agent import run_basic_summary_agent
from Model.agents.topic_sentiment_agent import run_topic_sentiment_agent
from Model.agents.comment_scorer import score_comments, compute_top_k
from Scraper.config.integration_settings import integration_settings
from Model.agents.orchestrator import orchestrate
from Scraper.deep.apify.router import route_url_to_strategy
from Model.models.schemas import (
    SummarizeRequest,
    RawComment,
    CommentSource,
    AnalysisCancelledError,
    ApifyRouterTimeoutError,
)
from Scraper.utils.comment_cleaner import sanitize_comment_dicts_for_llm

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)

app = FastAPI()

CACHE_TTL = 300
BASIC_MIN_COMMENTS = 10
BASIC_SOFT_MIN_COMMENTS = 8
DEEP_FRONTEND_MIN_COMMENTS = 5
_analysis_cache: dict[str, tuple[dict, float]] = {}
# url -> (comments, set_at_timestamp, raw_html_signature). The signature
# lets deep mode detect when a fresh raw_html matches whatever produced the
# cached comments — in that case re-scraping the same DOM is pointless.
_basic_comment_cache: dict[str, tuple[list[dict[str, Any]], float, str]] = {}
_active_tasks: dict[str, threading.Event] = {}


def _api_debug(stage: str, **fields: Any):
    logger.info("[API DEBUG][%s] %s", stage, fields)


def _raw_html_cache_signature(raw_html: str | None) -> str:
    """Return a stable signature for DOM-based cache isolation.

    Basic mode depends on the exact captured DOM. A bool like raw_html=True is
    not enough: after the user scrolls and captures more comments, using the
    old cache would make the frontend keep showing stale counts.
    """
    if not raw_html:
        return "none"
    digest = hashlib.sha1(raw_html.encode("utf-8", errors="ignore")).hexdigest()[:16]
    return f"sha1:{digest}:bytes={len(raw_html)}"


def _cache_key(url: str, mode: str, raw_html_signature: str) -> str:
    return f"{url}|{mode}|raw_html={raw_html_signature}"


def _get_cache(url: str, mode: str, raw_html_signature: str) -> dict | None:
    key = _cache_key(url, mode, raw_html_signature)
    entry = _analysis_cache.get(key)
    if entry is None:
        return None

    result, ts = entry
    if time.time() - ts > CACHE_TTL:
        _analysis_cache.pop(key, None)
        return None

    _api_debug("cache_hit", key=key, url=url, mode=mode, raw_html_signature=raw_html_signature)
    return result


def _set_cache(url: str, mode: str, raw_html_signature: str, result: dict):
    key = _cache_key(url, mode, raw_html_signature)
    _analysis_cache[key] = (result, time.time())
    _api_debug(
        "cache_set",
        key=key,
        url=url,
        mode=mode,
        raw_html_signature=raw_html_signature,
        result_keys=sorted(result.keys()),
    )


def _basic_comment_cache_ttl_seconds() -> int:
    return max(0, int(integration_settings.BASIC_COMMENT_CACHE_TTL_SECONDS))


def _purge_expired_basic_comment_cache(now: float | None = None):
    now_ts = now if now is not None else time.time()
    ttl = _basic_comment_cache_ttl_seconds()

    if ttl <= 0:
        if _basic_comment_cache:
            _basic_comment_cache.clear()
            _api_debug("basic_comment_cache_cleared", reason="ttl_disabled")
        return

    expired_urls = [
        url
        for url, (_comments, ts, _sig) in _basic_comment_cache.items()
        if now_ts - ts > ttl
    ]
    for url in expired_urls:
        _basic_comment_cache.pop(url, None)

    if expired_urls:
        _api_debug(
            "basic_comment_cache_purged",
            expired_count=len(expired_urls),
            remaining_count=len(_basic_comment_cache),
        )


def _get_basic_comment_cache(url: str) -> list[dict[str, Any]]:
    _purge_expired_basic_comment_cache()
    entry = _basic_comment_cache.get(url)
    if entry is None:
        return []

    comments, _ts, _sig = entry
    _api_debug(
        "basic_comment_cache_hit",
        url=url,
        comment_count=len(comments),
        ttl_seconds=_basic_comment_cache_ttl_seconds(),
    )
    return [dict(comment) for comment in comments]


def _get_basic_comment_cache_signature(url: str) -> str | None:
    """Return the raw_html signature stored alongside cached basic comments,
    or None if there is no cache entry. Used by deep mode to detect when
    `request.raw_html` matches the DOM that produced the cached comments,
    so we can skip re-running scrape_comments_normal on a 4–5 MB HTML
    blob that would yield exactly the same items."""
    _purge_expired_basic_comment_cache()
    entry = _basic_comment_cache.get(url)
    if entry is None:
        return None
    _comments, _ts, signature = entry
    return signature or None


def _set_basic_comment_cache(
    url: str,
    comments: list[dict[str, Any]],
    raw_html_signature: str = "",
):
    ttl = _basic_comment_cache_ttl_seconds()
    if ttl <= 0:
        _basic_comment_cache.pop(url, None)
        _api_debug("basic_comment_cache_skip", url=url, reason="ttl_disabled")
        return

    cached_comments = [dict(comment) for comment in comments]
    _basic_comment_cache[url] = (cached_comments, time.time(), raw_html_signature)
    _purge_expired_basic_comment_cache()
    _api_debug(
        "basic_comment_cache_set",
        url=url,
        comment_count=len(cached_comments),
        ttl_seconds=ttl,
        raw_html_signature=raw_html_signature or "none",
    )


def _merge_seed_comments(*comment_groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()

    for group in comment_groups:
        for comment in group or []:
            text_key = str(comment.get("text") or "").strip().lower()
            author_key = str(comment.get("author") or "").strip().lower()
            timestamp_key = str(comment.get("timestamp") or "").strip().lower()
            if not text_key:
                continue
            dedupe_key = (text_key, author_key, timestamp_key)
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            merged.append(dict(comment))

    return merged


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class AnalyzeRequest(BaseModel):
    page_url: str
    raw_html: str | None = None
    mode: Literal["basic", "deep_comments"] = "basic"
    fetch_comments: bool = False
    comment_limit: int | None = None
    task_id: str | None = None


class CancelRequest(BaseModel):
    task_id: str


@app.get("/")
def root():
    """Health-check endpoint used by uptime probes and the extension's
    backend-reachable check on popup open."""
    return {"message": "Backend is running"}


@app.post("/api/cancel")
def cancel_analysis(request: CancelRequest):
    """Cooperatively cancel an in-flight analysis.

    Looks up the ``threading.Event`` registered for ``request.task_id``
    in ``_active_tasks`` and sets it. Downstream scraper / LLM stages
    check this event at safe checkpoints and raise
    :class:`AnalysisCancelledError` so the user sees a fast exit
    rather than waiting for the natural completion of a long
    Playwright run or Apify task.

    Returns ``{status: "ok"}`` when the cancel signal was delivered or
    ``{status: "not_found"}`` if the task already finished or never
    existed.
    """
    cancel_event = _active_tasks.get(request.task_id)
    if cancel_event is None:
        return {
            "status": "not_found",
            "task_id": request.task_id,
            "message": "Task not found or already finished.",
        }

    cancel_event.set()
    _api_debug(
        "cancel_request",
        task_id=request.task_id,
        active_task_count=len(_active_tasks),
    )
    return {
        "status": "ok",
        "task_id": request.task_id,
        "message": "Cancellation signal sent.",
    }


@app.get("/api/platform-profile")
def get_platform_profile(page_url: str):
    """Describe what the backend knows about ``page_url`` before any
    scraping starts.

    The extension calls this on popup open to decide which UI affordances
    to enable — whether the page is a recognised platform, whether a
    specialized Apify route exists, and whether deep mode can run
    without the usual "loaded comment gate" threshold (review sites
    where the page exposes very few comments in static HTML but the
    Apify route can fetch many more).
    """
    platform = detect_platform(page_url)
    route = route_url_to_strategy(page_url)
    comment_source = _detect_comment_source(page_url)
    frontend_platform = _platform_to_frontend_key(platform)
    recognized_by_backend = platform != "Generic"
    should_prefer_backend_verification = recognized_by_backend or route is not None
    allows_deep_without_loaded_comment_gate = _allows_deep_without_loaded_comment_gate(page_url)

    payload = {
        "status": "ok",
        "page_url": page_url,
        "detected_platform": platform,
        "frontend_platform": frontend_platform,
        "comment_source": _comment_source_response_value(comment_source, platform),
        "recognized_by_backend": recognized_by_backend,
        "has_specialized_apify_route": route is not None,
        "should_prefer_backend_verification": should_prefer_backend_verification,
        "allows_deep_without_loaded_comment_gate": allows_deep_without_loaded_comment_gate,
        "deep_loaded_comment_gate_min": 0
        if allows_deep_without_loaded_comment_gate
        else DEEP_FRONTEND_MIN_COMMENTS + 1,
        "route": dict(route) if route else None,
    }
    _api_debug("platform_profile", **payload)
    return payload


def _resolve_comment_limit(req: AnalyzeRequest) -> int:
    if req.comment_limit is not None:
        return req.comment_limit
    if req.mode == "deep_comments" or req.fetch_comments:
        return 200
    return 50


def _allows_deep_without_loaded_comment_gate(page_url: str) -> bool:
    return route_url_to_strategy(page_url) is not None


def _get_comment_source_member(name: str, fallback: CommentSource = CommentSource.GENERIC) -> CommentSource:
    """Return a CommentSource member when the schema supports it.

    This keeps platform onboarding backwards-compatible: adding a new parser
    should not crash older schema files that do not yet define the matching
    CommentSource enum member.
    """
    return getattr(CommentSource, name, fallback)


def _detect_comment_source(page_url: str) -> CommentSource:
    platform = detect_platform(page_url)
    source_map = {
        "YouTube": CommentSource.YOUTUBE,
        "Reddit": CommentSource.REDDIT,
        "X": CommentSource.X,
        "GoogleReviews": CommentSource.GOOGLE_REVIEWS,
        "AmazonReviews": CommentSource.AMAZON_REVIEWS,
        "BookingReviews": _get_comment_source_member("BOOKING_REVIEWS"),
        "Bilibili": _get_comment_source_member("BILIBILI"),
        "TikTok": _get_comment_source_member("TIKTOK"),
        "LinkedIn": _get_comment_source_member("LINKEDIN"),
    }
    return source_map.get(platform, CommentSource.GENERIC)


def _platform_to_frontend_key(platform: str) -> str:
    safe_platform = str(platform or "").strip()
    if not safe_platform:
        return "generic"

    special_cases = {
        "generic": "generic",
        "youtube": "youtube",
        "tiktok": "tiktok",
        "linkedin": "linkedin",
        "x": "x",
    }
    lowered = safe_platform.lower()
    if lowered in special_cases:
        return special_cases[lowered]

    normalized = re.sub(r"(?<!^)(?=[A-Z])", "_", safe_platform).lower()
    return normalized or "generic"


def _comment_source_response_value(source: CommentSource, detected_platform: str | None = None) -> str:
    """Return the platform key exposed to the frontend/LLM string layer.

    Some older schemas may not define CommentSource.TIKTOK yet. In that case
    _detect_comment_source() intentionally falls back to GENERIC so Pydantic
    still accepts SummarizeRequest, but the response should still tell the
    frontend that the detected platform is TikTok.
    """
    if detected_platform and detected_platform != "Generic":
        return _platform_to_frontend_key(detected_platform)
    return source.value if hasattr(source, "value") else str(source)


def _is_detected_platform(detected_platform: str | None, platform_name: str) -> bool:
    return str(detected_platform or "").strip().lower() == platform_name.lower()


def _build_raw_comment(comment: dict[str, Any]) -> RawComment:
    metadata = dict(comment.get("metadata") or {})
    raw_type = str(comment.get("type") or metadata.get("type") or "").strip().lower()
    is_reply = bool(comment.get("is_reply", raw_type == "reply"))
    if raw_type:
        metadata.setdefault("type", raw_type)

    return RawComment(
        text=comment.get("text", ""),
        likes=comment.get("likes", 0),
        timestamp=comment.get("timestamp"),
        author=comment.get("author"),
        is_reply=is_reply,
        reply_depth=comment.get("reply_depth", 0),
        parent_comment_id=comment.get("parent_comment_id"),
        source_comment_id=comment.get("source_comment_id"),
        metadata=metadata,
    )


def _resolve_sanitize_min_quality(
    source: CommentSource,
    mode: str,
    detected_platform: str | None = None,
) -> float:
    if mode == "basic" and source == CommentSource.AMAZON_REVIEWS:
        # Amazon review pages often contain short multilingual reviews that are
        # valid but score too low under the generic UI/ad filter threshold.
        return 0.18
    if mode == "basic" and _is_detected_platform(detected_platform, "TikTok"):
        # TikTok has many valid short replies/emojis. Keep this slightly lower
        # than the generic page threshold so sanitizer does not erase real
        # visible comments after the specialized parser has accepted them.
        return 0.18
    return 0.28


def _should_preserve_sanitized_comment_order(detected_platform: str | None) -> bool:
    return _is_detected_platform(detected_platform, "FacebookComments") or _is_detected_platform(
        detected_platform,
        "InstagramComments",
    )


def _should_allow_limited_basic(
    source: CommentSource,
    usable_comments: int,
    fetch_diagnostic: dict[str, Any] | None,
) -> bool:
    if usable_comments >= BASIC_MIN_COMMENTS or usable_comments < BASIC_SOFT_MIN_COMMENTS:
        return False
    if source not in {CommentSource.GENERIC, CommentSource.AMAZON_REVIEWS, CommentSource.GOOGLE_REVIEWS}:
        return False
    if not fetch_diagnostic:
        return False

    page_type = str(fetch_diagnostic.get("page_type") or "")
    recommended_action = str(fetch_diagnostic.get("recommended_action") or "")
    widget_state = fetch_diagnostic.get("widget_state") or {}
    widget_detected = bool(widget_state.get("widget_detected"))

    if page_type == "review_widget_page":
        return True
    if widget_detected and recommended_action in {"limited_but_usable", "try_load_more", "scroll_more"}:
        return True
    return False


def _preview_comments(comments: list[dict[str, Any]], limit: int = 3) -> list[dict[str, Any]]:
    preview: list[dict[str, Any]] = []
    for item in comments[:limit]:
        preview.append(
            {
                "text": str(item.get("text", ""))[:120],
                "author": item.get("author"),
                "likes": item.get("likes"),
                "timestamp": item.get("timestamp"),
                "metadata": item.get("metadata"),
            }
        )
    return preview


def _sync_basic_fetch_diagnostic(
    fetch_diagnostic: dict[str, Any] | None,
    *,
    detected_platform: str,
    extracted_count: int,
    sanitized_count: int,
    min_desired_comments: int = 50,
) -> dict[str, Any] | None:
    """Align frontend diagnostic with the actual normal scrape result.

    Preflight runs before the real parser. For TikTok, the specialized normal
    parser is the source of truth because it is the path used for actual Basic
    Analysis.
    """
    if not _is_detected_platform(detected_platform, "TikTok"):
        return fetch_diagnostic

    diagnostic = dict(fetch_diagnostic or {})
    diagnostic.setdefault("mode", "basic")
    diagnostic["platform"] = "TikTok"
    diagnostic["loaded_comment_count"] = extracted_count
    diagnostic["usable_comment_count"] = sanitized_count
    diagnostic["sanitized_comment_count"] = sanitized_count

    if extracted_count <= 0:
        recommended_action = "comments_not_ready"
        message = "No TikTok comments were detected in the current DOM."
    elif extracted_count < BASIC_MIN_COMMENTS:
        recommended_action = "scroll_more"
        message = (
            f"Only {extracted_count} TikTok comments were detected in the current DOM "
            f"({sanitized_count} usable after cleaning). Scroll further for better coverage."
        )
    elif extracted_count < min_desired_comments:
        recommended_action = "limited_but_usable"
        message = (
            f"{extracted_count} TikTok comments were detected in the current DOM "
            f"({sanitized_count} usable after cleaning). Basic Analysis can run now, "
            "but more scrolling may improve coverage."
        )
    else:
        recommended_action = "ready"
        message = (
            f"{extracted_count} TikTok comments were detected in the current DOM "
            f"({sanitized_count} usable after cleaning). Basic Analysis is ready."
        )

    diagnostic["recommended_action"] = recommended_action
    diagnostic["message"] = message

    widget_state = dict(diagnostic.get("widget_state") or {})
    widget_state.update(
        {
            "widget_detected": extracted_count > 0,
            "summary_shell_detected": False,
            "item_marker_detected": extracted_count > 0,
            "widget_markers": ["tiktok_specialized_parser"] if extracted_count else [],
            "summary_markers": [],
            "item_markers": ["tiktok_comment_card"] if extracted_count else [],
        }
    )
    diagnostic["widget_state"] = widget_state
    return diagnostic


def _build_basic_warning(
    *,
    detected_platform: str,
    usable_count: int,
    fetch_diagnostic: dict[str, Any] | None,
) -> str:
    if usable_count < BASIC_MIN_COMMENTS:
        if _is_detected_platform(detected_platform, "LinkedIn"):
            return (
                f"Only {usable_count} usable LinkedIn comments were collected from the current page. "
                "Basic Analysis will continue, but results may be low coverage."
            )
        if _is_detected_platform(detected_platform, "TikTok"):
            return (
                f"Only {usable_count} usable TikTok comments were collected. "
                "Basic Analysis will continue, but results may be low coverage. "
                "Scroll further down the TikTok comment panel for better coverage."
            )

        return (
            f"Only {usable_count} usable comments were collected. "
            "Basic Analysis will continue, but results may be low coverage. "
            "Scroll further down or use Deep Comment Analysis for better coverage."
        )

    if usable_count < 20:
        if _is_detected_platform(detected_platform, "LinkedIn"):
            platform_word = "LinkedIn comments"
            location_word = "from the current page"
        else:
            platform_word = "TikTok comments" if _is_detected_platform(detected_platform, "TikTok") else "comments"
            location_word = "in the current page DOM"
        return (
            f"Only {usable_count} {platform_word} were available {location_word}. "
            "Scroll further down or use Deep Comment Analysis for better coverage."
        )

    if usable_count < 50:
        if _is_detected_platform(detected_platform, "LinkedIn"):
            platform_word = "LinkedIn comments"
            location_word = "from the current page"
        else:
            platform_word = "TikTok comments" if _is_detected_platform(detected_platform, "TikTok") else "comments"
            location_word = "in the current page DOM"
        return (
            f"{usable_count} {platform_word} were available {location_word}. "
            "Basic Analysis can run now, but Deep Analysis may capture more."
        )

    return ""


@app.post("/api/analyze")
async def analyze_comments(request: AnalyzeRequest):
    """Main analysis endpoint — runs scraping + LLM summarization.

    Two pipeline modes are selected by ``request.mode``:

    * ``"basic"`` — parses ``request.raw_html`` with the normal-mode
      scraper, then runs the lightweight ``basic_summary_agent`` and
      ``topic_sentiment_agent`` for a fast first response. Sub-second
      to a few seconds typical latency.
    * ``"deep_comments"`` — combines the basic-mode result with the
      deep scraper layer (Playwright + Apify-routed store actors) and
      then dispatches the full ``orchestrate`` pipeline (summary +
      topic / sentiment + audience profile + aggregator). 10 s – a few
      minutes depending on Apify wait time.

    Result-level caching keyed on ``(page_url, mode, raw_html_signature)``
    short-circuits repeated requests inside ``CACHE_TTL``. The
    associated ``threading.Event`` is registered in ``_active_tasks``
    so :func:`cancel_analysis` can interrupt this call cooperatively.
    """
    task_id = request.task_id or str(uuid.uuid4())
    has_raw_html = bool(request.raw_html)
    raw_html_signature = _raw_html_cache_signature(request.raw_html)
    detected_platform = detect_platform(request.page_url)
    _purge_expired_basic_comment_cache()

    cached = _get_cache(request.page_url, request.mode, raw_html_signature)
    if cached is not None:
        cached_response = dict(cached)
        cached_response["task_id"] = task_id
        return cached_response

    cancel_event = threading.Event()
    _active_tasks[task_id] = cancel_event
    _api_debug(
        "task_registered",
        task_id=task_id,
        url=request.page_url,
        mode=request.mode,
        active_task_count=len(_active_tasks),
    )

    comment_source = _detect_comment_source(request.page_url)
    platform_value = _comment_source_response_value(comment_source, detected_platform)
    limit = _resolve_comment_limit(request)

    _api_debug(
        "request",
        task_id=task_id,
        mode=request.mode,
        fetch_comments=request.fetch_comments,
        resolved_limit=limit,
        url=request.page_url,
    )

    _api_debug(
        "request_context",
        task_id=task_id,
        source=str(comment_source),
        detected_platform=detected_platform,
        platform_value=platform_value,
        has_raw_html=has_raw_html,
        raw_html_bytes=len(request.raw_html or ""),
        raw_html_signature=raw_html_signature,
        comment_limit=request.comment_limit,
    )

    if request.raw_html:
        raw_html_lower = request.raw_html.lower()
        _api_debug(
            "raw_html_markers",
            task_id=task_id,
            has_ytd_thread="ytd-comment-thread-renderer" in request.raw_html,
            has_ytd_view_model="ytd-comment-view-model" in request.raw_html,
            has_ytd_comment_renderer="ytd-comment-renderer" in request.raw_html,
            has_content_text="content-text" in request.raw_html,
            has_ytInitialData="ytInitialData" in request.raw_html,
            has_tiktok_comment="comment" in raw_html_lower and "tiktok" in raw_html_lower,
            has_tiktok_comment_e2e="data-e2e=\"comment" in raw_html_lower or "data-e2e='comment" in raw_html_lower,
            has_tiktok_comment_wrapper="divcommentobjectwrapper" in raw_html_lower or "commentobjectwrapper" in raw_html_lower,
            has_tiktok_comment_level="comment-level" in raw_html_lower,
            has_tiktok_comment_username="comment-username" in raw_html_lower,
            has_tiktok_comment_time="comment-time" in raw_html_lower,
            has_tiktok_digg="digg" in raw_html_lower,
        )

    try:
        comments_list: list[dict] = []
        warning = ""
        fetch_diagnostic: dict[str, Any] | None = None
        # Vendor-reported coverage stats (BV / PR / Yotpo / TP). Only set in
        # deep mode when a review-platform adapter fires. Surfaced to the
        # popup so it can render a tooltip explaining "18 comments analyzed"
        # against the underlying ratings-only / unfetched breakdown.
        coverage_payload: dict[str, Any] | None = None
        # LinkedIn /feed/ deep-mode URL rewrite. Only assigned in the deep
        # branch when scrape_deep auto-locates a focused post and rewrites
        # page_url to its canonical form. Default-initialised here so the
        # response dict can reference it from either mode without an
        # UnboundLocalError on basic-mode runs.
        linkedin_synthesized_post_url: str | None = None

        if request.mode == "basic":
            if not request.raw_html:
                raise HTTPException(
                    status_code=400,
                    detail="Basic analysis requires raw_html from the frontend, but none was provided.",
                )

            fetch_diagnostic = inspect_page_comment_readiness(
                request.raw_html,
                request.page_url,
                min_desired_comments=50,
            )

            _api_debug("preflight", task_id=task_id, diagnostic=fetch_diagnostic)

            # Hard gate: if the readiness step flagged the host as
            # structurally non-analyzable (code/document editor, cloud
            # console, AI-chat surface, …), bail out before running
            # the scraper at all. Otherwise the generic smart-detect
            # path would pick up repeated CodeMirror token <span>s
            # (Overleaf), Notion blocks, Figma layers, etc. and feed
            # source-code fragments to the LLM as if they were
            # comments. See utils/page_analyzability.py.
            if fetch_diagnostic.get("recommended_action") == "not_analyzable":
                non_analyzable = fetch_diagnostic.get("non_analyzable") or {}
                _api_debug(
                    "basic_non_analyzable_host",
                    task_id=task_id,
                    source=str(comment_source),
                    reason=non_analyzable.get("reason"),
                    matched_host_fragment=non_analyzable.get("matched_host_fragment"),
                )
                raise HTTPException(
                    status_code=400,
                    detail=(
                        fetch_diagnostic.get("message")
                        or "This page does not appear to have user comments to analyse."
                    ),
                )

            extracted_comments = scrape_comments_normal(
                request.raw_html,
                request.page_url,
                limit,
            )
            extracted_count = len(extracted_comments)

            _api_debug(
                "normal_scrape",
                task_id=task_id,
                extracted_count=extracted_count,
                sample=_preview_comments(extracted_comments),
            )

            sanitize_min_quality = _resolve_sanitize_min_quality(comment_source, request.mode, detected_platform)
            comments_list = sanitize_comment_dicts_for_llm(
                extracted_comments,
                keep_max=limit,
                min_quality=sanitize_min_quality,
                preserve_order=_should_preserve_sanitized_comment_order(detected_platform),
            )

            _api_debug(
                "post_sanitize",
                task_id=task_id,
                mode=request.mode,
                source=str(comment_source),
                detected_platform=detected_platform,
                extracted_count=extracted_count,
                sanitized_count=len(comments_list),
                min_quality=sanitize_min_quality,
                sample=_preview_comments(comments_list),
            )

            fetch_diagnostic = _sync_basic_fetch_diagnostic(
                fetch_diagnostic,
                detected_platform=detected_platform,
                extracted_count=extracted_count,
                sanitized_count=len(comments_list),
                min_desired_comments=50,
            )

            _api_debug(
                "post_sanitize_diagnostic",
                task_id=task_id,
                diagnostic=fetch_diagnostic,
            )

            # Composite analyzability gate. The host blocklist already
            # fired at preflight, so here we evaluate the
            # post-extraction layers: code/markup classifier
            # (Overleaf-style false positives) and metadata-shape
            # classifier (LMS-description / article-page false
            # positives where smart-detect grouped article paragraphs
            # as if they were comments). See utils/page_analyzability.py.
            if comments_list:
                analyzable = verify_page_is_analyzable(
                    request.page_url,
                    comments=comments_list,
                )
                if not analyzable["analyzable"]:
                    _api_debug(
                        "basic_non_analyzable_content",
                        task_id=task_id,
                        source=str(comment_source),
                        reason=analyzable["reason"],
                        evidence=analyzable["evidence"],
                    )
                    fetch_diagnostic = dict(fetch_diagnostic)
                    fetch_diagnostic["recommended_action"] = "not_analyzable"
                    fetch_diagnostic["non_analyzable"] = {
                        "reason": analyzable["reason"],
                        **analyzable["evidence"],
                    }
                    raise HTTPException(
                        status_code=400,
                        detail=analyzable["message"]
                        or (
                            "This page does not appear to have user comments to analyse."
                        ),
                    )

            if not comments_list:
                _api_debug(
                    "basic_no_comments_after_extraction",
                    task_id=task_id,
                    source=str(comment_source),
                    preflight=fetch_diagnostic,
                )
                if extracted_count > 0:
                    detail = (
                        f"{extracted_count} comments were detected, but none passed the sanitizer. "
                        "Please lower the sanitizer threshold for this platform or inspect post_sanitize logs."
                    )
                else:
                    detail = (
                        "No comments were detected. Please scroll to the comments section and try again, "
                        "or use Deep Comment Analysis."
                    )
                raise HTTPException(status_code=400, detail=detail)

            _set_basic_comment_cache(
                request.page_url,
                comments_list,
                raw_html_signature=raw_html_signature,
            )

            warning = _build_basic_warning(
                detected_platform=detected_platform,
                usable_count=len(comments_list),
                fetch_diagnostic=fetch_diagnostic,
            )

            if warning:
                if len(comments_list) < BASIC_MIN_COMMENTS and _should_allow_limited_basic(
                    comment_source,
                    len(comments_list),
                    fetch_diagnostic,
                ):
                    _api_debug(
                        "basic_low_count_allowed",
                        task_id=task_id,
                        usable_comments=len(comments_list),
                        soft_min_required=BASIC_SOFT_MIN_COMMENTS,
                        min_required=BASIC_MIN_COMMENTS,
                        fetch_diagnostic=fetch_diagnostic,
                    )
                else:
                    _api_debug(
                        "basic_low_coverage_warning",
                        task_id=task_id,
                        usable_comments=len(comments_list),
                        min_required=BASIC_MIN_COMMENTS,
                        warning=warning,
                    )

        else:
            sanitize_min_quality = _resolve_sanitize_min_quality(comment_source, request.mode, detected_platform)
            basic_seed_comments: list[dict[str, Any]] = []
            cached_basic_comments = _get_basic_comment_cache(request.page_url)
            cached_signature = _get_basic_comment_cache_signature(request.page_url)

            # Re-extracting from raw_html costs ~50s on heavy SPAs. Skip
            # it when the cached basic comments were produced by THIS
            # exact raw_html (signature match) — re-running the same
            # scraper on the same DOM is a guaranteed no-op. Falls
            # through to a fresh extract when no cache exists or the
            # raw_html has changed (user scrolled, more reviews loaded).
            raw_html_already_in_cache = bool(
                request.raw_html
                and cached_basic_comments
                and cached_signature
                and cached_signature == raw_html_signature
            )

            if request.raw_html and not raw_html_already_in_cache:
                seed_extracted_comments = scrape_comments_normal(
                    request.raw_html,
                    request.page_url,
                    limit,
                )
                basic_seed_comments = sanitize_comment_dicts_for_llm(
                    seed_extracted_comments,
                    keep_max=limit,
                    min_quality=sanitize_min_quality,
                    preserve_order=_should_preserve_sanitized_comment_order(detected_platform),
                )
                _api_debug(
                    "deep_seed_from_basic",
                    task_id=task_id,
                    seed_extracted_count=len(seed_extracted_comments),
                    seed_sanitized_count=len(basic_seed_comments),
                    sample=_preview_comments(basic_seed_comments),
                )
            elif raw_html_already_in_cache:
                _api_debug(
                    "deep_seed_skip_redundant_extract",
                    task_id=task_id,
                    cached_count=len(cached_basic_comments),
                    raw_html_signature=raw_html_signature,
                    reason="cached_signature_matches_request",
                )

            basic_seed_comments = _merge_seed_comments(basic_seed_comments, cached_basic_comments)
            if basic_seed_comments:
                _api_debug(
                    "deep_seed_combined",
                    task_id=task_id,
                    combined_seed_count=len(basic_seed_comments),
                    cached_seed_count=len(cached_basic_comments),
                    has_raw_html_seed=bool(request.raw_html),
                    sample=_preview_comments(basic_seed_comments),
                )

            # `deep_output_state` is the channel scrape_deep uses to surface
            # diagnostic info we want exposed to the popup (today: vendor
            # `coverage` stats from the BV / PR / Yotpo / TP adapters that
            # power the "Comments analyzed: N (?)" tooltip). Always-empty
            # when no embedded review-platform adapter fired.
            deep_output_state: dict[str, Any] = {}
            comments_list = await run_in_threadpool(
                scrape_comments_deep,
                request.page_url,
                limit,
                cancel_event,
                request.raw_html or None,
                basic_seed_comments or None,
                deep_output_state,
            )
            extracted_count = len(comments_list)
            coverage_payload = deep_output_state.get("coverage") or None
            # When deep mode was started on /feed/ we may have rewritten
            # the URL to the focused post's canonical /feed/update/ form
            # via raw_html parsing. Surface the rewrite to the popup so
            # users see "Auto-located the post you opened" and aren't
            # confused that the result is for one specific card on a
            # multi-card feed page. None in the normal happy path.
            linkedin_synthesized_post_url = (
                deep_output_state.get("linkedin_synthesized_post_url") or None
            )

            _api_debug(
                "deep_scrape",
                task_id=task_id,
                extracted_count=extracted_count,
                sample=_preview_comments(comments_list),
            )

            comments_list = sanitize_comment_dicts_for_llm(
                comments_list,
                keep_max=limit,
                min_quality=sanitize_min_quality,
                preserve_order=_should_preserve_sanitized_comment_order(detected_platform),
            )
            _api_debug(
                "deep_post_sanitize",
                task_id=task_id,
                mode=request.mode,
                source=str(comment_source),
                detected_platform=detected_platform,
                extracted_count=extracted_count,
                sanitized_count=len(comments_list),
                min_quality=sanitize_min_quality,
                sample=_preview_comments(comments_list),
            )

            deep_count_gate_bypassed = _allows_deep_without_loaded_comment_gate(request.page_url)
            fetch_diagnostic = {
                "mode": "deep_comments",
                "loaded_comment_count": len(comments_list),
                "allows_deep_without_loaded_comment_gate": deep_count_gate_bypassed,
                "deep_loaded_comment_gate_min": 0
                if deep_count_gate_bypassed
                else DEEP_FRONTEND_MIN_COMMENTS + 1,
                "recommended_action": "ready" if comments_list else "retry_or_use_page_scroll",
                "message": (
                    f"Deep Analysis fetched {len(comments_list)} comments."
                    if comments_list
                    else "Deep Analysis could not fetch comments."
                ),
            }

            if not comments_list:
                if comment_source == CommentSource.REDDIT:
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            "Reddit blocks reliable backend scraping for deep analysis. "
                            "Please use Normal mode on the Reddit page, or include raw_html in your Deep mode request."
                        ),
                    )

                raise HTTPException(
                    status_code=400,
                    detail=(
                        "Deep analysis failed to fetch comments. "
                        "The automated scraper could not load or detect the comments section."
                    ),
                )

            # Compose the user-facing "few comments" warning.
            #
            # Old behaviour: any count < 50 triggered "...may load comments
            # dynamically or expose only a limited portion." That phrasing
            # is appropriate when we genuinely don't know if there's more
            # content to fetch — but on review-platform pages where the
            # vendor adapter (Bazaarvoice etc.) returned authoritative
            # coverage stats, it's actively misleading: we DO know the
            # vendor only has e.g. 18 reviews with written text and 45
            # rating-only stubs, so claiming we "may have missed" some
            # makes users think the scraper failed. Use the structured
            # `coverage_payload` to write a faithful message instead.
            total_text_reviews = len(comments_list)
            if coverage_payload:
                total_reviews = int(coverage_payload.get("total") or 0)
                with_text = int(coverage_payload.get("with_text") or 0)
                ratings_only = int(coverage_payload.get("ratings_only") or 0)
                if (
                    total_reviews > 0
                    and total_text_reviews >= with_text > 0
                    and ratings_only > 0
                ):
                    with_text_noun = "review" if with_text == 1 else "reviews"
                    ratings_only_noun = "review" if ratings_only == 1 else "reviews"
                    ratings_only_verb = "is" if ratings_only == 1 else "are"
                    warning = (
                        f"Found {with_text} {with_text_noun} with written "
                        f"feedback. The other {ratings_only} "
                        f"{ratings_only_noun} on this product "
                        f"{ratings_only_verb} rating-only (star score, "
                        "no text to analyze)."
                    )
                # When ratings_only == 0 (we got everything that exists)
                # and the count is just naturally low, no warning is
                # warranted — leave `warning` as the empty string set
                # at the top of the handler.
            elif total_text_reviews < 50:
                warning = (
                    f"Deep Analysis fetched {total_text_reviews} comments. "
                    "This page may load comments dynamically or expose only a limited portion."
                )

        if cancel_event.is_set():
            raise AnalysisCancelledError("Analysis was cancelled during comment collection.")

        _api_debug(
            "comment_collection_completed",
            task_id=task_id,
            mode=request.mode,
            source=str(comment_source),
            comments_count=len(comments_list),
        )


# ---------- LLM Analysis Stage ----------

        # Basic Mode Analysis
        if request.mode == "basic":
            comment_scores = score_comments(comments_list)
            top_k = compute_top_k(len(comments_list))
            _api_debug(
                "basic_summary_start",
                task_id=task_id,
                comment_count=len(comments_list),
                source=str(comment_source),
                top_k=top_k,
            )
            summary_future = run_in_threadpool(
                run_basic_summary_agent,
                comments_list,
                platform_value,
                request.page_url,
                cancel_event,
                comment_scores,
            )
            sentiment_future = run_in_threadpool(
                run_topic_sentiment_agent,
                comments_list,
                platform_value,
            )
            summary_outcome, sentiment_outcome = await asyncio.gather(
                summary_future,
                sentiment_future,
                return_exceptions=True,
            )

            if isinstance(summary_outcome, BaseException):
                raise summary_outcome
            result = summary_outcome

            analysis_payload = result.dict()
            sentiment_failed = isinstance(sentiment_outcome, BaseException)
            if sentiment_failed:
                logger.warning(
                    "Basic-mode sentiment analysis failed: %s", sentiment_outcome
                )
            else:
                analysis_payload["sentiment"] = sentiment_outcome.sentiment.dict()

            _api_debug(
                "basic_summary_finished",
                task_id=task_id,
                summary_chars=len(getattr(result, "summary", "") or ""),
                sentiment_included=not sentiment_failed,
                sentiment_overall=(
                    sentiment_outcome.sentiment.overall
                    if not sentiment_failed else None
                ),
                sentiment_tone_distribution=(
                    sentiment_outcome.sentiment.tone_distribution
                    if not sentiment_failed else None
                ),
                per_comment_count=(
                    len(sentiment_outcome.sentiment.per_comment or [])
                    if not sentiment_failed else 0
                ),
            )

            if cancel_event.is_set():
                raise AnalysisCancelledError("Analysis was cancelled during the LLM stage.")

            response = {
                "status": "ok",
                "task_id": task_id,
                "analysisMode": request.mode,
                "platform": platform_value,
                "comments_count": len(comments_list),
                "comments": comments_list,
                "warning": warning,
                "fetch_diagnostic": fetch_diagnostic,
                "coverage": coverage_payload,
                "linkedin_synthesized_post_url": linkedin_synthesized_post_url,
                "analysis": analysis_payload,
            }

            _api_debug(
                "response_summary",
                task_id=task_id,
                platform=response["platform"],
                comments_count=response["comments_count"],
                warning=warning,
                fetch_diagnostic=fetch_diagnostic,
                coverage=coverage_payload,
                linkedin_synthesized_post_url=linkedin_synthesized_post_url,
                analysis_keys=sorted(response["analysis"].keys()),
            )

            _set_cache(request.page_url, request.mode, raw_html_signature, response)
            _api_debug("response_returned", task_id=task_id)
            return response

        # Deep Mode Analysis
        raw_comments = [_build_raw_comment(c) for c in comments_list]

        _api_debug(
            "llm_request_prepared",
            task_id=task_id,
            mode=request.mode,
            source=str(comment_source),
            final_comment_count=len(raw_comments),
        )

        summarize_req = SummarizeRequest(
            comments=raw_comments,
            source=comment_source,
            analysis_mode=request.mode,
            page_url=request.page_url,
        )

        _api_debug(
            "orchestrate_request",
            task_id=task_id,
            page_url=request.page_url,
            page_title=summarize_req.page_title,
            source=str(comment_source),
            analysis_mode=request.mode,
            comment_count=len(raw_comments),
        )
        result = await run_in_threadpool(orchestrate, summarize_req, cancel_event)
        _api_debug("orchestrate_finished", task_id=task_id)

        if cancel_event.is_set():
            raise AnalysisCancelledError("Analysis was cancelled during the LLM stage.")

        response = {
            "status": "ok",
            "task_id": task_id,
            "analysisMode": request.mode,
            "platform": platform_value,
            "comments_count": len(comments_list),
            "comments": comments_list,
            "warning": warning,
            "fetch_diagnostic": fetch_diagnostic,
            "coverage": coverage_payload,
            "linkedin_synthesized_post_url": linkedin_synthesized_post_url,
            "analysis": result.dict(),
        }

        _api_debug(
            "response_summary",
            task_id=task_id,
            platform=response["platform"],
            comments_count=response["comments_count"],
            warning=warning,
            fetch_diagnostic=fetch_diagnostic,
            coverage=coverage_payload,
            linkedin_synthesized_post_url=linkedin_synthesized_post_url,
            analysis_keys=sorted(response["analysis"].keys()),
        )

        _set_cache(request.page_url, request.mode, raw_html_signature, response)
        _api_debug("response_returned", task_id=task_id)
        return response

    except AnalysisCancelledError:
        _api_debug("task_cancelled", task_id=task_id, mode=request.mode, url=request.page_url)
        raise HTTPException(status_code=499, detail="Analysis cancelled by client.")
    except ApifyRouterTimeoutError as exc:
        # Cloud router exhausted its 180s downstream budget (currently only
        # Reddit emits this signal). Surface as a friendly 400 — the
        # frontend's NoCommentsState card recognises this message pattern
        # and shows a non-fatal "try again or pick a smaller thread" tip
        # instead of a red "Analysis failed" error card.
        _api_debug(
            "apify_router_timeout",
            task_id=task_id,
            mode=request.mode,
            url=request.page_url,
            platform=exc.platform,
            downstream_status=exc.downstream_status,
        )
        raise HTTPException(status_code=400, detail=exc.message)
    except HTTPException as exc:
        _api_debug(
            "http_exception",
            task_id=task_id,
            status_code=exc.status_code,
            detail=exc.detail,
        )
        raise
    except Exception as exc:
        logger.exception("[API DEBUG][unexpected_exception_trace] task_id=%s", task_id)
        _api_debug(
            "unexpected_exception",
            task_id=task_id,
            error_type=type(exc).__name__,
            message=str(exc),
        )

        raise HTTPException(
            status_code=500,
            detail=f"Analysis failed: {exc}",
        ) from exc

    finally:
        _active_tasks.pop(task_id, None)
        cancel_event.set()
        _api_debug(
            "task_cleanup",
            task_id=task_id,
            remaining_active_tasks=len(_active_tasks),
        )
