"""
Deep-mode scraping orchestration.

Strategy:
- YouTube: static extraction first, then a single Playwright fallback if coverage is limited
- Reddit: prefer frontend raw_html, otherwise JSON API
- Generic: static HTML extraction first, then Playwright fallback when needed

Fix focus:
- Avoid repeated YouTube local adaptive/probe loops in deep mode.
- Stop early as soon as merged comments reach max_comments.
- Do not run Apify assist after local already reached the requested count.
- Mask tokens/secrets in Apify error logs.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any
from urllib.parse import urlparse

from Model.models.schemas import AnalysisCancelledError, ApifyRouterTimeoutError

from ..config.scraper_models import CommentItem
from ..config.integration_settings import integration_settings
from ..utils.scraper_utils import (
    dedupe_comments,
    apply_rank,
    to_simple_dict,
    detect_platform,
    fetch_html,
)
from ..normal.scraper_normal import (
    extract_youtube_initial_data,
    collect_youtube_comments,
    scrape_reddit_comments,
    scrape_bilibili_comments,
    scrape_linkedin_comments,
    scrape_generic_comments,
    scrape_normal,
)
from ..normal.platforms.linkedin_normal import synthesize_linkedin_post_url_from_html
from .apify import (
    fetch_comments_via_apify,
    normalize_apify_results,
    route_url_to_strategy,
    run_specialized_apify_task,
)
from .adaptive import adaptive_result_is_sufficient, scrape_adaptive_comments
from .comment_cache import get_cached_deep_comments, set_cached_deep_comments

logger = logging.getLogger(__name__)


# YouTube deep mode previously spent several minutes in local adaptive/playwright
# even after normal parser had repeatedly produced max_comments. 200 is your current
# deep-mode default, so keep the requested API behavior while preventing accidental
# oversized local fetches.
YOUTUBE_LOCAL_HARD_CAP = 200

# Platforms where the adaptive network-JSON listener has a meaningful chance
# of capturing more comments than `_deep_generic` / `_deep_reddit` alone.
# Today only Bilibili matches: `_fetch_followup_comment_pages` knows how to
# page through `/x/v2/reply` URLs captured at scroll-time. For all other
# platforms adaptive ends up doing 30–90s of redundant Chromium scrolling
# whose results are subsumed by the dedicated fallback below — running it
# twice (adaptive then `_deep_generic`) just doubles the Playwright budget.
ADAPTIVE_NETWORK_JSON_PLATFORMS: frozenset[str] = frozenset({"Bilibili"})

# If generic/adaptive probing already has a useful number of comments and does not
# grow, it is better to finalize than keep waiting for a perfect max_comments fill.
MIN_USEFUL_LOCAL_COMMENTS = 50

# Minimum seed count above which we consider the rendered DOM already
# adequately captured. Below this, the Generic deep strategy will always
# attempt Playwright expansion regardless of pagination markers — it's
# the only chance to recover anything.
RAW_HTML_FAST_PATH_MIN = 5

# Substrings (lower-cased) that, when present in the captured raw_html,
# suggest the page exposes additional comments behind pagination /
# load-more affordances that Playwright expansion can surface. Used to
# decide whether the ~30–60s Playwright pass is worth running on top of
# the seeds the frontend already provided.
_RAW_HTML_PAGINATION_MARKERS: tuple[str, ...] = (
    "load more",
    "show more",
    "see more",
    "see all",
    "view all",
    "view more",
    "more reviews",
    "more comments",
    "more replies",
    "next page",
    "older comments",
    "older reviews",
    "bv-content-pagination",
    "review-pagination",
    'data-bv-show="reviews"',
    # Numeric-pagination shape markers. Caught by `_click_pagination_next`
    # in generic_expansion — sites with `<a aria-current="page">`,
    # `[class*="pagination"]`, or just a literal `aria-label="Next"`
    # arrow rarely use the textual "load more" hints above.
    'aria-current="page"',
    'aria-current="true"',
    'aria-label="next"',
    'aria-label="next page"',
    'class="pagination',
    "pagination__",
    "pagenum",
    "page-number",
    "加载更多",
    "查看更多",
    "下一页",
    "更多评论",
    "更多回复",
)


def _raw_html_suggests_more_content(raw_html: str | None) -> bool:
    """Cheap heuristic for 'is there more content the user hasn't loaded yet'.

    Scans the captured raw_html for pagination / load-more text and
    BV-style pagination class hooks. When this returns False, running
    Playwright expansion on top of the already-rendered DOM is unlikely
    to find anything new and the orchestrator can skip it.
    """
    if not raw_html:
        return False
    lowered = raw_html.lower()
    return any(marker in lowered for marker in _RAW_HTML_PAGINATION_MARKERS)


_SECRET_PATTERNS = (
    # Apify query token: ?token=apify_api_xxx or &token=xxx
    re.compile(r"([?&]token=)([^&\s]+)", re.IGNORECASE),
    # Raw Apify token appearing inside an exception string.
    re.compile(r"apify_api_[A-Za-z0-9_\-]+", re.IGNORECASE),
)


def _deep_debug(stage: str, **fields: Any):
    logger.info("[DEEP DEBUG][%s] %s", stage, fields)


def _check_cancelled(cancel_event, stage: str) -> None:
    if cancel_event and cancel_event.is_set():
        _deep_debug("cancelled", checkpoint=stage)
        raise AnalysisCancelledError("Analysis task was cancelled by the user.")


def _safe_error_text(exc: Exception | str) -> str:
    """Return an exception string with API tokens masked before logging."""
    text = str(exc)
    for pattern in _SECRET_PATTERNS:
        if "token=" in pattern.pattern:
            text = pattern.sub(r"\1***", text)
        else:
            text = pattern.sub("apify_api_***", text)
    return text


# LinkedIn URLs that point at a single post and therefore have a stable
# subject for deep analysis. Anything else (/feed/, /in/{slug}, /jobs/, ...)
# is a navigation surface where a deep run can't pick a target without
# guessing — Apify would receive an aggregator URL and either fail or
# silently scrape the wrong thing. We refuse those upfront and let the user
# copy a per-post link instead.
LINKEDIN_DEEP_POST_URL_PATH_MARKERS = ("/posts/", "/feed/update/", "/pulse/")


def _is_linkedin_post_detail_url(page_url: str | None) -> bool:
    if not page_url:
        return False
    try:
        path = (urlparse(page_url).path or "").lower()
    except Exception:
        return False
    return any(marker in path for marker in LINKEDIN_DEEP_POST_URL_PATH_MARKERS)


def _normalize_max_comments(max_comments: int | None) -> int:
    try:
        value = int(max_comments or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, value)


def _dedupe_limit(items: list[CommentItem], max_comments: int) -> list[CommentItem]:
    if max_comments <= 0:
        return []
    return dedupe_comments(items)[:max_comments]


def _finalize_items(items: list[CommentItem], max_comments: int) -> list[CommentItem]:
    return apply_rank(_dedupe_limit(items, max_comments))


def _to_result(items: list[CommentItem]) -> list[dict]:
    return [to_simple_dict(item) for item in items]


def _has_reached_target(items: list[CommentItem], max_comments: int) -> bool:
    # Both call sites pass an already-deduped list (the result of
    # `_dedupe_limit` or a list copy of `seed_items` which was itself
    # produced via `_dedupe_limit`). The previous `dedupe_comments(items)`
    # call here was rebuilding all four seen-key sets from scratch on
    # every check just to read its length — pure waste. A direct length
    # comparison is correctness-equivalent and saves one full keying pass
    # per stage transition.
    return max_comments > 0 and len(items) >= max_comments


def _maybe_cache_result(
    *,
    cache_context_free: bool,
    page_url: str,
    max_comments: int,
    result: list[dict],
    cache_safe: bool = True,
) -> None:
    # `cache_safe=False` is set by local strategies that hit a transient
    # block / page-load error on Playwright. Caching the resulting (often
    # empty) list would poison subsequent attempts at the same URL until
    # TTL — re-attempts after the block lifts must be allowed to repopulate.
    if cache_context_free and cache_safe:
        set_cached_deep_comments(page_url, max_comments, result)


def scrape_deep(
    page_url: str,
    max_comments: int = 200,
    cancel_event=None,
    raw_html: str | None = None,
    seed_comments: list[dict] | None = None,
    output_state: dict | None = None,
) -> list[dict]:
    """Deep scrape entrypoint.

    `output_state`, when provided, is populated with diagnostic info the API
    layer wants to surface to clients. Currently the only key written is
    `coverage` (vendor-reported total vs analyzable-text counts; populated
    by the embedded review-platform adapters), which the popup tooltip
    renders next to the "Comments analyzed" line. Always optional — passing
    `None` keeps the function's original list-returning semantics.
    """
    max_comments = _normalize_max_comments(max_comments)
    platform = detect_platform(page_url)
    trigger_count = max(1, int(integration_settings.APIFY_ASSIST_TRIGGER_COUNT))
    prioritize_apify = bool(integration_settings.APIFY_PRIORITIZE)
    route = route_url_to_strategy(page_url)

    raw_seed_comments = seed_comments or []
    converted_seed_items = _dicts_to_comment_items(
        raw_seed_comments,
        default_source="basic_seed",
    )
    seed_items = _dedupe_limit(converted_seed_items, max_comments)

    _deep_debug(
        "seed_dedupe",
        raw_seed_count=len(raw_seed_comments),
        converted_seed_count=len(converted_seed_items),
        deduped_seed_count=len(seed_items),
        sample=[
            {
                "text": item.text[:80],
                "author": (item.user or {}).get("display_name"),
                "source_comment_id": item.source_comment_id,
                "metadata": item.metadata,
            }
            for item in seed_items[:3]
        ],
    )
    cache_context_free = not seed_items and not raw_html
    local_fetch_budget = _resolve_fetch_budget(
        max_comments=max_comments,
        existing_count=len(seed_items),
    )

    _deep_debug(
        "start",
        url=page_url,
        platform=platform,
        max_comments=max_comments,
        apify_trigger_count=trigger_count,
        prioritize_apify=prioritize_apify,
        has_raw_html=bool(raw_html),
        seed_count=len(seed_items),
        local_fetch_budget=local_fetch_budget,
        specialized_route=route,
    )
    _check_cancelled(cancel_event, "deep_start")

    if max_comments <= 0:
        _deep_debug("finalize_empty_limit", url=page_url, platform=platform)
        return []

    # LinkedIn deep mode requires a per-post URL. On /feed/ or profile pages
    # there's no single subject for a deep run to target — Apify routes
    # would silently scrape the wrong thing. Before refusing outright, try
    # to synthesise the canonical URL of whichever post the user has
    # engaged with (expanded comments on). The post URN is recoverable
    # from the captured raw_html via data-urn attributes or the URN that
    # LinkedIn embeds in each comment's componentkey
    # (replaceableComment_urn:li:comment:(<parent_post>,<reply>)). When
    # synthesis succeeds we route Apify at the per-post URL transparently;
    # when it fails (no focused post → genuinely just browsing the feed)
    # we keep the original refusal so the popup surfaces an empty state
    # rather than a confident-but-wrong analysis.
    if platform == "LinkedIn" and not _is_linkedin_post_detail_url(page_url):
        synthesized_url = (
            synthesize_linkedin_post_url_from_html(raw_html) if raw_html else None
        )
        if synthesized_url:
            _deep_debug(
                "linkedin_deep_url_synthesized_from_feed",
                original_url=page_url,
                synthesized_url=synthesized_url,
                platform=platform,
            )
            # Surface the rewrite to the popup so it can render a
            # "Auto-located the post you opened" banner. Following the
            # `coverage` channel pattern: write into output_state, main.py
            # reads it, response includes it, frontend renders. Keeps the
            # rewrite transparent end-to-end without a magic warning
            # string the popup has to pattern-match.
            if isinstance(output_state, dict):
                output_state["linkedin_synthesized_post_url"] = synthesized_url
                output_state["linkedin_synthesized_from_url"] = page_url
            page_url = synthesized_url
            # Re-resolve the route with the rewritten URL so downstream
            # Apify dispatch picks up the post-detail context instead of
            # the original /feed/ matcher.
            route = route_url_to_strategy(page_url)
        else:
            _deep_debug(
                "linkedin_deep_url_not_post_detail",
                url=page_url,
                platform=platform,
                reason="deep_requires_post_detail_url",
                hint="Use 'Copy link to post' on the feed card to get a /feed/update/ URL.",
            )
            return []

    if local_fetch_budget <= 0:
        _check_cancelled(cancel_event, "finalize_seed_only")
        final_items = _finalize_items(seed_items, max_comments)
        _deep_debug(
            "finalize_seed_only",
            url=page_url,
            platform=platform,
            final_count=len(final_items),
        )
        return _to_result(final_items)

    # Only use deep cache when there is no request-specific raw_html/seed context.
    if not prioritize_apify and cache_context_free:
        cached_comments = get_cached_deep_comments(page_url, max_comments)
        if cached_comments is not None:
            _deep_debug(
                "cache_hit",
                url=page_url,
                platform=platform,
                cached_count=len(cached_comments),
                max_comments=max_comments,
            )
            return cached_comments[:max_comments]

    if route:
        specialized_items = _try_specialized_apify_route(
            page_url=page_url,
            route=route,
            max_comments=local_fetch_budget,
            cancel_event=cancel_event,
        )
        _check_cancelled(cancel_event, "specialized_route_complete")
        if specialized_items:
            _check_cancelled(cancel_event, "finalize_specialized")
            merged_items = _dedupe_limit(seed_items + specialized_items, max_comments)
            final_items = apply_rank(merged_items)
            _deep_debug(
                "finalize_specialized",
                url=page_url,
                platform=route.get("platform"),
                source="apify_specialized",
                final_count=len(final_items),
                seed_count=len(seed_items),
                apify_count=len(specialized_items),
                merged_count=len(merged_items),
                sample_metadata=[item.metadata for item in final_items[:3]],
            )
            result = _to_result(final_items)
            _maybe_cache_result(
                cache_context_free=cache_context_free,
                page_url=page_url,
                max_comments=max_comments,
                result=result,
            )
            return result

        _deep_debug(
            "specialized_fallback_local",
            url=page_url,
            platform=platform,
            routed_platform=route.get("platform"),
        )

    items = list(seed_items)
    local_items: list[CommentItem] = []
    apify_items: list[CommentItem] = []
    priority_apify_budget = local_fetch_budget

    if _has_reached_target(items, max_comments):
        final_items = _finalize_items(items, max_comments)
        _deep_debug(
            "finalize_seed_target_reached",
            url=page_url,
            platform=platform,
            final_count=len(final_items),
        )
        return _to_result(final_items)

    if _should_skip_apify_assist_after_specialized_route(platform, route):
        _deep_debug(
            "apify_priority_skipped_after_specialized_empty",
            url=page_url,
            platform=platform,
            reason="specialized_route_already_attempted",
        )
    elif prioritize_apify and local_fetch_budget > 0:
        _check_cancelled(cancel_event, "apify_priority_start")
        apify_items = fetch_comments_via_apify(
            page_url=page_url,
            platform=platform,
            max_comments=priority_apify_budget,
            existing_count=len(seed_items),
            cancel_event=cancel_event,
            target_max_comments=max_comments,
        )
        if apify_items:
            merged_items = _dedupe_limit(seed_items + apify_items, max_comments)
            final_items = apply_rank(merged_items)
            _deep_debug(
                "finalize_apify_priority",
                url=page_url,
                platform=platform,
                seed_count=len(seed_items),
                apify_count=len(apify_items),
                merged_count=len(merged_items),
                priority_apify_budget=priority_apify_budget,
                final_count=len(final_items),
            )
            result = _to_result(final_items)
            _maybe_cache_result(
                cache_context_free=cache_context_free,
                page_url=page_url,
                max_comments=max_comments,
                result=result,
            )
            return result

        _deep_debug(
            "apify_priority_done",
            url=page_url,
            platform=platform,
            seed_count=len(seed_items),
            apify_count=0,
            priority_apify_budget=priority_apify_budget,
        )

    local_fetch_budget = _resolve_fetch_budget(
        max_comments=max_comments,
        existing_count=len(items),
    )
    # Lets nested local strategies (currently `_deep_generic`) signal that
    # the result should not be cached — e.g. when Playwright was blocked
    # and the items list is therefore not authoritative.
    result_state: dict = {"cache_safe": True}
    if local_fetch_budget > 0:
        _check_cancelled(cancel_event, "local_strategy_start")
        local_items = _run_local_deep_strategy(
            platform=platform,
            page_url=page_url,
            max_comments=local_fetch_budget,
            cancel_event=cancel_event,
            raw_html=raw_html,
            seed_count=len(seed_items),
            result_state=result_state,
        )
        # When an embedded-review-platform adapter (Bazaarvoice, PowerReviews,
        # Yotpo, etc.) signals it returned authoritative review data, drop
        # *all* DOM-derived seeds in favor of the clean API output. Seeds
        # come from generic DOM scraping of the rendered page, which on BV-
        # style widgets routinely captures non-review fragments (rating
        # summaries like "4.7 — 13 of 16 reviewers recommend...", Q&A
        # snippets, partial layouts) alongside noisy duplicates of the
        # actual reviews. The API has no such artifacts.
        if result_state.get("api_authoritative"):
            dropped_seed_count = len(items)
            if dropped_seed_count:
                _deep_debug(
                    "seed_dropped_for_authoritative_api",
                    url=page_url,
                    platform=platform,
                    dropped_count=dropped_seed_count,
                    api_count=len(local_items),
                )
            items = []
        items = _dedupe_limit(items + local_items, max_comments)

    # Bubble per-vendor coverage stats out to the API layer (set as soon as
    # a review-platform adapter populates them). Done unconditionally rather
    # than gating on `local_fetch_budget > 0` so future entry points that
    # write `coverage` from elsewhere also propagate cleanly. Multiple
    # return paths follow below; copying once here covers them all.
    if output_state is not None:
        coverage_for_caller = result_state.get("coverage")
        if coverage_for_caller:
            output_state["coverage"] = coverage_for_caller

    _deep_debug(
        "primary_done",
        url=page_url,
        platform=platform,
        prioritize_apify=prioritize_apify,
        seed_count=len(seed_items),
        apify_priority_count=len(apify_items),
        local_count=len(local_items),
        primary_count=len(items),
    )

    # Important fix: if local fallback already reached max_comments, finalize now.
    # Previously the flow could continue into extra assist/fallback work, delaying the
    # response after the required comments were already available.
    if _has_reached_target(items, max_comments):
        _check_cancelled(cancel_event, "finalize_primary_target_reached")
        final_items = _finalize_items(items, max_comments)
        _deep_debug(
            "finalize_primary_target_reached",
            url=page_url,
            platform=platform,
            final_count=len(final_items),
            reason="primary_reached_max_comments",
        )
        result = _to_result(final_items)
        _maybe_cache_result(
            cache_context_free=cache_context_free,
            page_url=page_url,
            max_comments=max_comments,
            result=result,
            cache_safe=result_state.get("cache_safe", True),
        )
        return result

    apify_fetch_budget = _resolve_fetch_budget(
        max_comments=max_comments,
        existing_count=len(items),
    )
    apify_assist_items: list[CommentItem] = []
    skip_apify_assist = _should_skip_apify_assist_after_specialized_route(platform, route)
    if apify_fetch_budget > 0 and not prioritize_apify and not skip_apify_assist:
        _check_cancelled(cancel_event, "apify_assist_start")
        apify_assist_items = fetch_comments_via_apify(
            page_url=page_url,
            platform=platform,
            max_comments=apify_fetch_budget,
            existing_count=len(items),
            cancel_event=cancel_event,
            target_max_comments=max_comments,
        )

    if apify_assist_items:
        _deep_debug(
            "apify_assist_done",
            url=page_url,
            platform=platform,
            source="apify_assist",
            primary_count=len(items),
            apify_count=len(apify_assist_items),
            apify_fetch_budget=apify_fetch_budget,
            sample=[item.text[:120] for item in apify_assist_items[:3]],
            sample_metadata=[item.metadata for item in apify_assist_items[:3]],
        )
        items = _dedupe_limit(items + apify_assist_items, max_comments)
    else:
        _deep_debug(
            "apify_assist_done",
            url=page_url,
            platform=platform,
            source=(
                "skipped_after_specialized_route"
                if skip_apify_assist
                else "skipped_after_priority"
                if prioritize_apify
                else "apify_assist"
            ),
            primary_count=len(items),
            apify_count=0,
            apify_fetch_budget=apify_fetch_budget,
        )

    _check_cancelled(cancel_event, "finalize")
    final_items = _finalize_items(items, max_comments)
    _deep_debug(
        "finalize",
        url=page_url,
        platform=platform,
        final_count=len(final_items),
    )
    result = _to_result(final_items)
    _maybe_cache_result(
        cache_context_free=cache_context_free,
        page_url=page_url,
        max_comments=max_comments,
        result=result,
        cache_safe=result_state.get("cache_safe", True),
    )
    return result


def _try_specialized_apify_route(
    page_url: str,
    route: dict,
    max_comments: int,
    cancel_event=None,
) -> list[CommentItem]:
    if max_comments <= 0:
        return []

    _deep_debug(
        "specialized_route_start",
        url=page_url,
        route=route,
        source="apify_specialized",
        max_comments=max_comments,
    )

    try:
        _check_cancelled(cancel_event, "specialized_route_before_run")
        raw_items = asyncio.run(
            run_specialized_apify_task(
                url=page_url,
                route=route,
                max_comments=max_comments,
                cancel_event=cancel_event,
            )
        )
        _check_cancelled(cancel_event, "specialized_route_before_normalize")
        # Cloud router emits a single `_router_error` sentinel item when a
        # downstream platform actor (currently only Reddit) was killed by
        # the router's hard cap before it returned any usable data.
        # Surface it as a typed exception so the API layer can return an
        # HTTP 400 with a user-facing message — falling through to the
        # local Reddit scraper would re-spend 30-60s on a thread we
        # already know is too large to scrape inside the budget.
        for raw in raw_items:
            if isinstance(raw, dict) and raw.get("_router_error") == "downstream_timeout":
                _deep_debug(
                    "specialized_route_router_timeout",
                    url=page_url,
                    route=route,
                    downstream_status=raw.get("downstream_status"),
                )
                raise ApifyRouterTimeoutError(
                    str(raw.get("message"))
                    or "Reddit comment scraping exceeded the time budget.",
                    platform=str(raw.get("platform") or route.get("platform")),
                    downstream_status=raw.get("downstream_status"),
                )
        normalized_items = normalize_apify_results(
            items=raw_items,
            platform=route["platform"],
            source_url=page_url,
        )
        comment_items = [_dict_to_comment_item(item) for item in normalized_items]
        deduped_items = _dedupe_limit(comment_items, max_comments)
        _deep_debug(
            "specialized_route_done",
            url=page_url,
            route=route,
            source="apify_specialized",
            raw_count=len(raw_items),
            normalized_count=len(normalized_items),
            comment_count=len(deduped_items),
            sample_metadata=[item.metadata for item in deduped_items[:3]],
        )
        return deduped_items
    except (AnalysisCancelledError, ApifyRouterTimeoutError):
        _deep_debug(
            "specialized_route_propagating",
            url=page_url,
            route=route,
        )
        raise
    except Exception as exc:
        _deep_debug(
            "specialized_route_error",
            url=page_url,
            route=route,
            error_type=type(exc).__name__,
            error=_safe_error_text(exc),
        )
        return []


def _resolve_fetch_budget(max_comments: int, existing_count: int) -> int:
    """
    Return how many comments the next data source should attempt to fetch.

    Keep a small overlap buffer only when there are existing comments because some
    sources will overlap with seeds/static comments. This prevents under-filling the
    final deduped result without asking local Playwright for more than max_comments.
    """
    max_comments = _normalize_max_comments(max_comments)
    existing_count = max(0, int(existing_count or 0))

    if max_comments <= 0:
        return 0
    if existing_count <= 0:
        return max_comments
    if existing_count >= max_comments:
        return 0

    remaining = max_comments - existing_count
    overlap_buffer = min(20, max(5, existing_count // 4))
    return min(max_comments, remaining + overlap_buffer)


def _should_skip_apify_assist_after_specialized_route(platform: str, route: dict | None) -> bool:
    # If a specialized route exists, it has already been tried above. Retrying the
    # generic Apify assist usually causes duplicated waiting or duplicated 403 errors.
    return bool(route)


def _run_local_deep_strategy(
    platform: str,
    page_url: str,
    max_comments: int,
    cancel_event,
    raw_html: str | None,
    seed_count: int = 0,
    *,
    # Mutable dict the strategy mutates with run-level signals the caller
    # cares about. Currently only `cache_safe` (False if the Playwright
    # generic adapter hit a block / page-load error). Optional so call
    # sites that don't cache can ignore it.
    result_state: dict | None = None,
) -> list[CommentItem]:
    _check_cancelled(cancel_event, f"local_strategy_{platform.lower()}_start")
    max_comments = _normalize_max_comments(max_comments)
    if max_comments <= 0:
        return []

    if platform == "LinkedIn":
        if raw_html:
            return _deep_linkedin(
                page_url,
                max_comments,
                raw_html,
                cancel_event,
            )
        _deep_debug(
            "linkedin_local_skipped",
            url=page_url,
            reason="missing_frontend_captured_dom",
        )
        return []

    # Important fix for YouTube:
    # The previous flow always ran scrape_adaptive_comments() first. In your log,
    # that path kept scrolling/parsing YouTube HTML repeatedly even after 200 comments
    # were already parsed. For YouTube deep mode, use a direct YouTube strategy instead
    # of the generic adaptive probe. This avoids double Playwright passes and gives the
    # YouTube-specific code a single clear target.
    if platform == "YouTube":
        youtube_items = _deep_youtube(
            page_url,
            max_comments=min(max_comments, YOUTUBE_LOCAL_HARD_CAP),
            cancel_event=cancel_event,
            raw_html=raw_html,
            seed_count=seed_count,
        )
        deduped = _dedupe_limit(youtube_items, max_comments)
        _deep_debug(
            "local_strategy_done",
            url=page_url,
            platform=platform,
            adaptive_count=0,
            fallback_count=len(youtube_items),
            merged_count=len(deduped),
            reason="youtube_direct_strategy_skip_adaptive",
        )
        return deduped

    # Fast path: when the frontend has captured a rendered DOM and the
    # platform is plain "Generic" (no specialized Apify route, no platform-
    # specific re-fetcher that could meaningfully add coverage), scrape
    # the raw_html directly and skip the entire adaptive + Playwright
    # chain. On heavy SPAs (JB Hi-Fi, many independent retailers) headless
    # Playwright re-renders cannot reproduce the user's hydrated session,
    # so adaptive grinds for several minutes and returns product-feature
    # noise; the rendered DOM the user is actually looking at is the only
    # authoritative data source we have. This shortcut turns a typical
    # 4-minute deep run on those pages into a sub-second collection step.
    if platform == "Generic" and raw_html:
        # Embedded review-platform fast path: many large retailers and DTC
        # brands embed third-party UGC widgets (Bazaarvoice, PowerReviews,
        # Yotpo, Trustpilot) which hydrate client-side. Headless Playwright
        # frequently fails to render them (lazy load + bot detection), but
        # each vendor exposes a public read API whose required credentials
        # are inline in the captured raw_html. The adapter registry probes
        # each vendor in turn; the first hit short-circuits the whole
        # Playwright pass. On non-matching pages every adapter early-rejects
        # via its own marker pre-filter, so the cumulative cost is trivial.
        from .platforms import REVIEW_PLATFORM_ADAPTERS, adapter_source_tag

        for adapter in REVIEW_PLATFORM_ADAPTERS:
            api_dicts = adapter(
                page_url=page_url,
                raw_html=raw_html,
                max_comments=max_comments,
                cancel_event=cancel_event,
                # Adapters can write per-vendor diagnostics here (e.g. BV's
                # coverage breakdown for the popup tooltip). The same dict
                # already carries `cache_safe` / `api_authoritative` /
                # `replaced_seed_source_ids` set by other branches.
                result_state=result_state,
            )
            if not api_dicts:
                continue
            source_tag = adapter_source_tag(adapter)
            api_items = _dicts_to_comment_items(api_dicts, default_source=source_tag)
            deduped = _dedupe_limit(api_items, max_comments)
            # When a review-platform API resolves cleanly we treat its
            # output as authoritative for the page's review content and
            # ask scrape_deep to discard *all* DOM-derived seeds. The
            # seeds are produced by generic DOM scraping and routinely
            # capture non-review fragments (rating-summary blocks,
            # "X out of Y reviewers recommend" aggregates, Q&A snippets)
            # alongside noisy duplicates of the actual reviews — keeping
            # any of them next to a clean API response just adds noise to
            # the LLM input. Earlier per-id matching missed aggregate
            # leftovers because their DOM-assigned `source_comment_id`
            # (e.g. `bv-reviews-overall-ratings-container`) doesn't match
            # the API id pattern (`bv-review-<numeric>`).
            if result_state is not None:
                result_state["api_authoritative"] = True
            _deep_debug(
                "review_platform_api_hit",
                url=page_url,
                platform=platform,
                adapter=source_tag,
                api_count=len(api_items),
                deduped_count=len(deduped),
                seed_count=seed_count,
            )
            return deduped

        # main.py's deep branch already extracts `seed_comments` from the
        # same raw_html and passes them in via `seed_count`. Re-running
        # scrape_normal here would just duplicate that work for zero gain.
        # Two questions remain:
        #   1. Should we run Playwright expansion to surface more reviews
        #      than the captured DOM holds? (the user explicitly asked
        #      Generic deep to attempt scroll/click expansion)
        #   2. Or is the captured DOM already saturated, in which case
        #      Playwright is just paid latency?
        # `_raw_html_suggests_more_content` answers (1)/(2) cheaply by
        # scanning raw_html for pagination / load-more affordances.
        suggests_more = _raw_html_suggests_more_content(raw_html)
        seeds_meet_min = seed_count >= RAW_HTML_FAST_PATH_MIN

        if seeds_meet_min and not suggests_more:
            _deep_debug(
                "generic_fastpath_no_expansion",
                url=page_url,
                platform=platform,
                reason="seeds_sufficient_no_pagination_markers",
                seed_count=seed_count,
            )
            return []

        # Run Playwright with proactive expansion (scroll-to-bottom +
        # click any visible Load More / Next Page / See All / 加载更多
        # button, repeated until growth stops or the wall-clock budget
        # exhausts). Adaptive is bypassed entirely for this path — on
        # heavy Generic SPAs adaptive's repeated DOM probing produces
        # 30+ noise rows in 3 minutes and adds nothing useful next to
        # what the frontend already captured.
        _deep_debug(
            "generic_expansion_start",
            url=page_url,
            platform=platform,
            seed_count=seed_count,
            suggests_more=suggests_more,
            seeds_meet_min=seeds_meet_min,
        )
        try:
            from .playwright.generic import scrape_generic_with_playwright

            pw_outcome = scrape_generic_with_playwright(
                page_url,
                max_comments=max_comments,
                cancel_event=cancel_event,
                platform="Generic",
            )
            if result_state is not None and not pw_outcome.is_cacheable:
                result_state["cache_safe"] = False
            pw_items = list(pw_outcome.items or [])
            _deep_debug(
                "generic_expansion_done",
                url=page_url,
                platform=platform,
                pw_status=pw_outcome.status,
                pw_reason=pw_outcome.reason,
                pw_count=len(pw_items),
            )
        except Exception as exc:
            _deep_debug(
                "generic_expansion_error",
                url=page_url,
                platform=platform,
                error_type=type(exc).__name__,
                error=_safe_error_text(exc),
            )
            pw_items = []

        return _dedupe_limit(pw_items, max_comments)

    adaptive_items: list[CommentItem] = []
    if platform in ADAPTIVE_NETWORK_JSON_PLATFORMS:
        adaptive_result = scrape_adaptive_comments(
            page_url=page_url,
            max_comments=max_comments,
            platform=platform,
            cancel_event=cancel_event,
            raw_html=raw_html,
            seed_count=seed_count,
        )
        _check_cancelled(cancel_event, f"local_strategy_{platform.lower()}_after_adaptive")

        adaptive_items = _dedupe_limit(adaptive_result.items, max_comments)
        _deep_debug(
            "adaptive_probe_done",
            url=page_url,
            platform=platform,
            strategy=adaptive_result.strategy,
            count=len(adaptive_items),
            blocked_reason=adaptive_result.blocked_reason,
            signals=adaptive_result.signals,
        )

        if adaptive_result_is_sufficient(adaptive_items, max_comments):
            _deep_debug(
                "adaptive_sufficient",
                url=page_url,
                platform=platform,
                adaptive_count=len(adaptive_items),
                max_comments=max_comments,
            )
            return adaptive_items[:max_comments]
    else:
        _deep_debug(
            "adaptive_skipped",
            url=page_url,
            platform=platform,
            max_comments=max_comments,
            reason="no_network_json_fetcher_for_platform",
        )

    fallback_items: list[CommentItem]
    _check_cancelled(cancel_event, f"local_strategy_{platform.lower()}_before_fallback")

    if platform == "Reddit":
        fallback_items = _deep_reddit(
            page_url,
            max_comments,
            raw_html,
            cancel_event,
            seed_count=seed_count,
        )

    elif platform in {
        "Bilibili",
        "X",
        "BestBuy",
        "FacebookComments",
        "InstagramComments",
        "AgodaReviews",
    }:
        fallback_items = _deep_generic(
            page_url,
            max_comments,
            cancel_event,
            platform=platform,
            result_state=result_state,
            raw_html=raw_html,
            seed_count=seed_count,
        )

    else:
        fallback_items = _deep_generic(
            page_url,
            max_comments,
            cancel_event,
            result_state=result_state,
            raw_html=raw_html,
            seed_count=seed_count,
        )

    merged_items = _dedupe_limit(adaptive_items + fallback_items, max_comments)

    _deep_debug(
        "local_strategy_done",
        url=page_url,
        platform=platform,
        adaptive_count=len(adaptive_items),
        fallback_count=len(fallback_items),
        merged_count=len(merged_items),
    )

    return merged_items


def _deep_youtube(
    page_url: str,
    max_comments: int,
    cancel_event,
    raw_html: str | None = None,
    seed_count: int = 0,
) -> list[CommentItem]:
    from .playwright.youtube import scrape_youtube_with_playwright

    _check_cancelled(cancel_event, "youtube_start")
    max_comments = min(_normalize_max_comments(max_comments), YOUTUBE_LOCAL_HARD_CAP)
    if max_comments <= 0:
        return []

    static_items: list[CommentItem] = []

    # When seeds were already extracted upstream from the same raw_html (in
    # main.py / scrape_deep), both the raw_html re-parse and the additional
    # fetch_html → ytInitialData probe cover the same content seeds already
    # captured — re-running them just adds 5–15s of duplicate work for
    # data dedupe will collapse anyway. Skip straight to the Playwright
    # phase, which is the only path that surfaces *new* comments beyond
    # what the rendered DOM already contained.
    seeds_cover_static = bool(raw_html) and seed_count > 0

    if seeds_cover_static:
        _deep_debug(
            "youtube_static_skipped_seed_present",
            url=page_url,
            seed_count=seed_count,
            max_comments=max_comments,
        )
    else:
        # If the frontend already captured DOM, parse that first. This is fast and avoids
        # launching Playwright when the page already contains enough comments.
        if raw_html:
            _deep_debug(
                "youtube_raw_html_start",
                url=page_url,
                max_comments=max_comments,
                raw_html_bytes=len(raw_html),
            )
            try:
                raw_comments = scrape_normal(raw_html, page_url, max_comments)
                raw_items = _dicts_to_comment_items(raw_comments, default_source="youtube_raw_html")
                static_items = _dedupe_limit(static_items + raw_items, max_comments)
                _deep_debug(
                    "youtube_raw_html_done",
                    url=page_url,
                    raw_count=len(raw_comments),
                    static_count=len(static_items),
                )
            except Exception as exc:
                _deep_debug(
                    "youtube_raw_html_error",
                    url=page_url,
                    error_type=type(exc).__name__,
                    error=_safe_error_text(exc),
                )

            _check_cancelled(cancel_event, "youtube_after_raw_html")
            if len(static_items) >= max_comments:
                _deep_debug(
                    "youtube_raw_html_sufficient",
                    url=page_url,
                    static_count=len(static_items),
                    max_comments=max_comments,
                )
                return static_items[:max_comments]

        _deep_debug("youtube_static_start", url=page_url, max_comments=max_comments)

        try:
            html = fetch_html(page_url)
            payload = extract_youtube_initial_data(html)
            if payload:
                payload_items = dedupe_comments(collect_youtube_comments(payload))
                static_items = _dedupe_limit(static_items + payload_items, max_comments)
                _deep_debug(
                    "youtube_static_done",
                    url=page_url,
                    payload_count=len(payload_items),
                    static_count=len(static_items),
                )
            else:
                _deep_debug("youtube_static_empty_payload", url=page_url)
        except Exception as exc:
            _deep_debug(
                "youtube_static_error",
                url=page_url,
                error_type=type(exc).__name__,
                error=_safe_error_text(exc),
            )
            static_items = _dedupe_limit(static_items, max_comments)

    _check_cancelled(cancel_event, "youtube_after_static")

    # Static data is rarely perfect on YouTube, but if it is already close enough,
    # avoid Playwright. This prevents deep mode from spending minutes to chase the
    # last few comments.
    if max_comments <= 50:
        target_for_static_only = max_comments
    else:
        target_for_static_only = max(120, min(max_comments, int(max_comments * 0.9)))

    if len(static_items) >= target_for_static_only:
        _deep_debug(
            "youtube_static_sufficient",
            url=page_url,
            static_count=len(static_items),
            target_for_static_only=target_for_static_only,
        )
        return static_items[:max_comments]

    _check_cancelled(cancel_event, "youtube_before_playwright")

    dynamic_budget = _resolve_fetch_budget(
        max_comments=max_comments,
        existing_count=len(static_items),
    )
    if dynamic_budget <= 0:
        _deep_debug(
            "youtube_pw_skipped_no_budget",
            url=page_url,
            static_count=len(static_items),
            max_comments=max_comments,
        )
        return static_items[:max_comments]

    _deep_debug(
        "youtube_pw_start",
        url=page_url,
        static_count=len(static_items),
        target_for_static_only=target_for_static_only,
        dynamic_budget=dynamic_budget,
    )

    dynamic_items = scrape_youtube_with_playwright(
        page_url,
        max_comments=dynamic_budget,
        cancel_event=cancel_event,
    )
    dynamic_items = _dedupe_limit(dynamic_items, dynamic_budget)

    _check_cancelled(cancel_event, "youtube_after_playwright")
    merged_items = _dedupe_limit(static_items + dynamic_items, max_comments)

    _deep_debug(
        "youtube_pw_done",
        url=page_url,
        static_count=len(static_items),
        dynamic_count=len(dynamic_items),
        merged_count=len(merged_items),
        max_comments=max_comments,
    )

    return merged_items


def _deep_reddit(
    page_url: str,
    max_comments: int,
    raw_html: str | None,
    cancel_event,
    seed_count: int = 0,
) -> list[CommentItem]:
    _check_cancelled(cancel_event, "reddit_start")
    max_comments = _normalize_max_comments(max_comments)
    if max_comments <= 0:
        return []

    _deep_debug(
        "reddit_start",
        url=page_url,
        max_comments=max_comments,
        has_raw_html=bool(raw_html),
        seed_count=seed_count,
    )

    if raw_html and seed_count <= 0:
        normal_comments = scrape_normal(raw_html, page_url, max_comments)
        if normal_comments:
            _deep_debug(
                "reddit_raw_html_hit",
                url=page_url,
                comment_count=len(normal_comments),
            )
            return _dicts_to_comment_items(normal_comments, default_source="reddit_raw_html")
        _deep_debug("reddit_raw_html_empty", url=page_url)
    elif raw_html:
        _deep_debug(
            "reddit_raw_html_skipped_seed_present",
            url=page_url,
            seed_count=seed_count,
        )

    try:
        _check_cancelled(cancel_event, "reddit_before_api")
        items = scrape_reddit_comments(page_url, max_comments=max_comments)
        if items:
            items = _dedupe_limit(items, max_comments)
            _deep_debug(
                "reddit_api_hit",
                url=page_url,
                comment_count=len(items),
            )
            return items
        _deep_debug("reddit_api_empty", url=page_url)
        _deep_debug(
            "reddit_backend_likely_blocked",
            url=page_url,
            reason="reddit_verification_or_empty_backend_response",
        )
    except Exception as exc:
        _deep_debug(
            "reddit_api_error",
            url=page_url,
            error_type=type(exc).__name__,
            error=_safe_error_text(exc),
        )

    return []


def _deep_linkedin(
    page_url: str,
    max_comments: int,
    raw_html: str | None,
    cancel_event,
) -> list[CommentItem]:
    _check_cancelled(cancel_event, "linkedin_start")
    max_comments = _normalize_max_comments(max_comments)
    if max_comments <= 0:
        return []

    _deep_debug(
        "linkedin_raw_html_start",
        url=page_url,
        max_comments=max_comments,
        has_raw_html=bool(raw_html),
        raw_html_bytes=len(raw_html or ""),
    )

    if not raw_html:
        _deep_debug(
            "linkedin_raw_html_empty",
            url=page_url,
            reason="missing_frontend_captured_dom",
        )
        return []

    try:
        raw_items = scrape_linkedin_comments(
            raw_html,
            page_url=page_url,
            max_comments=max_comments,
        )
    except Exception as exc:
        _deep_debug(
            "linkedin_raw_html_error",
            url=page_url,
            error_type=type(exc).__name__,
            error=_safe_error_text(exc),
        )
        return []

    linkedin_items = [
        _relabel_item_for_platform(
            item,
            "LinkedIn",
            "linkedin_raw_html",
            page_url,
        )
        for item in raw_items
    ]
    deduped_items = _dedupe_limit(linkedin_items, max_comments)

    _deep_debug(
        "linkedin_raw_html_done",
        url=page_url,
        raw_count=len(raw_items),
        final_count=len(deduped_items),
        sample_metadata=[item.metadata for item in deduped_items[:3]],
    )

    return deduped_items


def _relabel_item_for_platform(
    item: CommentItem,
    platform: str,
    source: str,
    source_url: str,
) -> CommentItem:
    metadata = dict(item.metadata or {})
    original_platform = metadata.get("platform")
    original_source = metadata.get("source")

    if original_platform and original_platform != platform:
        metadata.setdefault("raw_platform", original_platform)

    if original_source and original_source != source:
        metadata.setdefault("raw_source", original_source)

    metadata["platform"] = platform
    metadata["source"] = source
    metadata.setdefault("source_url", source_url)

    item.metadata = metadata
    return item


def _deep_generic(
    page_url: str,
    max_comments: int,
    cancel_event,
    platform: str = "Generic",
    *,
    result_state: dict | None = None,
    raw_html: str | None = None,
    seed_count: int = 0,
) -> list[CommentItem]:
    from .playwright.generic import scrape_generic_with_playwright

    _check_cancelled(cancel_event, f"{platform.lower()}_start")
    max_comments = _normalize_max_comments(max_comments)
    if max_comments <= 0:
        return []

    static_items: list[CommentItem] = []

    # When seeds were already extracted upstream from this raw_html (in
    # main.py / scrape_deep), re-running scrape_normal / scrape_*_comments
    # here just rebuilds the same items dedupe will collapse — wasted CPU
    # on multi-MB SPA HTML.
    skip_static_due_to_seeds = bool(raw_html) and seed_count > 0
    # For the pure-Generic catch-all without a captured DOM, fetch_html
    # cannot render JS — the static result is almost always empty on
    # modern SPAs, but the round-trip still costs 5–15s. Skip it and let
    # Playwright be the only path.
    skip_static_due_to_unrendered_generic = (not raw_html) and platform == "Generic"

    if skip_static_due_to_seeds or skip_static_due_to_unrendered_generic:
        _deep_debug(
            "generic_static_skipped",
            url=page_url,
            platform=platform,
            reason=(
                "seeds_cover_raw_html"
                if skip_static_due_to_seeds
                else "generic_without_raw_html_skip_fetch_html"
            ),
            seed_count=seed_count,
            max_comments=max_comments,
        )
    else:
        _deep_debug(
            "generic_static_start",
            url=page_url,
            platform=platform,
            max_comments=max_comments,
            has_raw_html=bool(raw_html),
        )

        try:
            # Prefer the frontend's already-rendered DOM when it's been
            # forwarded — fetch_html doesn't run JS, so any review widget
            # that hydrates client-side (Bazaarvoice etc.) won't appear in
            # its response. The user's session, by contrast, has the widget
            # fully expanded.
            if raw_html:
                html = raw_html
            else:
                html = fetch_html(page_url)
            if platform == "Bilibili":
                static_items = scrape_bilibili_comments(html, max_comments=max_comments)
            elif platform != "Generic":
                normal_comments = scrape_normal(html, page_url, max_comments)
                static_items = [
                    _relabel_item_for_platform(
                        item,
                        platform,
                        f"{platform.lower()}_static_dom",
                        page_url,
                    )
                    for item in _dicts_to_comment_items(
                        normal_comments,
                        default_source=f"{platform.lower()}_static_dom",
                    )
                ]
            else:
                static_items = scrape_generic_comments(html, max_comments=max_comments)

            static_items = _dedupe_limit(static_items, max_comments)
            _deep_debug(
                "generic_static_done",
                url=page_url,
                platform=platform,
                static_count=len(static_items),
            )
        except Exception as exc:
            _deep_debug(
                "generic_static_error",
                url=page_url,
                platform=platform,
                error_type=type(exc).__name__,
                error=_safe_error_text(exc),
            )
            static_items = []

    _check_cancelled(cancel_event, f"{platform.lower()}_after_static")

    static_sufficient_threshold = (
        max_comments
        if max_comments <= 20
        else max(40, min(max_comments, int(max_comments * 0.8)))
    )

    if len(static_items) >= static_sufficient_threshold:
        _deep_debug(
            "generic_static_sufficient",
            url=page_url,
            platform=platform,
            static_count=len(static_items),
            target_for_static_only=static_sufficient_threshold,
        )
        return static_items[:max_comments]

    _check_cancelled(cancel_event, f"{platform.lower()}_before_playwright")

    dynamic_budget = _resolve_fetch_budget(
        max_comments=max_comments,
        existing_count=len(static_items),
    )
    if dynamic_budget <= 0:
        _deep_debug(
            "generic_pw_skipped_no_budget",
            url=page_url,
            platform=platform,
            static_count=len(static_items),
        )
        return static_items[:max_comments]

    _deep_debug(
        "generic_pw_start",
        url=page_url,
        platform=platform,
        static_count=len(static_items),
        dynamic_budget=dynamic_budget,
    )

    pw_outcome = scrape_generic_with_playwright(
        page_url,
        max_comments=dynamic_budget,
        cancel_event=cancel_event,
        platform=platform,
    )
    dynamic_items = _dedupe_limit(pw_outcome.items, dynamic_budget)

    if result_state is not None and not pw_outcome.is_cacheable:
        # Tell scrape_deep not to cache the merged result for this URL —
        # the empty list we'd cache otherwise would mask a transient block
        # for the entire TTL window.
        result_state["cache_safe"] = False

    _check_cancelled(cancel_event, f"{platform.lower()}_after_playwright")
    merged_items = _dedupe_limit(static_items + dynamic_items, max_comments)

    _deep_debug(
        "generic_pw_done",
        url=page_url,
        platform=platform,
        static_count=len(static_items),
        dynamic_count=len(dynamic_items),
        merged_count=len(merged_items),
        pw_status=pw_outcome.status,
        pw_reason=pw_outcome.reason,
    )

    return merged_items


def _dicts_to_comment_items(
    comments: list[dict],
    default_source: str,
) -> list[CommentItem]:
    return [
        _dict_to_comment_item(
            comment,
            default_source=default_source,
        )
        for comment in comments
        if isinstance(comment, dict)
    ]


def _dict_to_comment_item(
    comment: dict,
    default_source: str = "apify_specialized",
) -> CommentItem:
    metadata = dict(comment.get("metadata") or {})
    user_obj = comment.get("user") if isinstance(comment.get("user"), dict) else {}

    author = (
        comment.get("author")
        or user_obj.get("display_name")
        or metadata.get("author")
        or metadata.get("author_name")
    )

    source_comment_id = (
        comment.get("source_comment_id")
        or metadata.get("source_comment_id")
        or metadata.get("comment_id")
        or metadata.get("commentId")
        or metadata.get("review_id")
        or metadata.get("reviewId")
    )

    if isinstance(source_comment_id, str):
        bad_ids = {
            "none",
            "null",
            "undefined",
            "nan",
            "comment",
            "comments",
            "body",
            "content",
            "main",
            "header",
            "footer",
            "author",
            "author-text",
            "published-time-text",
            "toolbar",
            "menu",
            "button",
            "replies",
            "reply",
            "container",
            "wrapper",
            "root",
        }
        if source_comment_id.strip().lower() in bad_ids:
            source_comment_id = None

    metadata.setdefault("platform", comment.get("platform") or metadata.get("platform"))
    metadata.setdefault(
        "source_url",
        comment.get("sourceUrl") or comment.get("source_url") or metadata.get("source_url"),
    )
    metadata.setdefault("source", default_source)

    if source_comment_id:
        metadata.setdefault("source_comment_id", source_comment_id)
        metadata.setdefault("comment_id", source_comment_id)

    if author:
        metadata.setdefault("author", author)

    raw_type = str(comment.get("type") or metadata.get("type") or "").strip().lower()
    if raw_type:
        metadata.setdefault("type", raw_type)

    is_reply = bool(comment.get("is_reply", raw_type == "reply"))

    return CommentItem(
        text=comment.get("text", ""),
        likes=comment.get("likes", 0),
        timestamp=comment.get("timestamp"),
        is_reply=is_reply,
        reply_depth=comment.get("reply_depth", 0),
        parent_comment_id=comment.get("parent_comment_id") or metadata.get("parent_comment_id"),
        source_comment_id=source_comment_id,
        user={
            "display_name": author,
            "account_age_days": None,
            "country": None,
        },
        metadata=metadata,
    )
