"""
Normal-mode scraping public entrypoint.

This layer keeps the external API stable while delegating the
platform-specific logic to smaller modules.
"""

from __future__ import annotations

import logging
from typing import Any

from ..utils.scraper_utils import apply_rank, clean_text, dedupe_comments, detect_platform, fetch_html, to_simple_dict
from .detection.page_types import detect_normal_page_type
from .generic.generic_normal import (
    scrape_generic_comments,
    scrape_generic_structured_only,
)
from .platforms.agoda_reviews_normal import scrape_agoda_reviews_comments
from .platforms.amazon_reviews_normal import scrape_amazon_reviews
from .platforms.bestbuy_reviews_normal import scrape_bestbuy_reviews_comments
from .platforms.bilibili_normal import scrape_bilibili_comments
from .platforms.booking_reviews_normal import scrape_booking_reviews_comments
from .platforms.google_reviews_normal import scrape_google_reviews_comments
from .platforms.linkedin_normal import scrape_linkedin_comments
from .platforms.reddit_normal import merge_reddit_basic_sources, scrape_reddit_comments, scrape_reddit_dom_comments
from .platforms.social_comments_normal import scrape_facebook_comments, scrape_instagram_comments
from .platforms.x_normal import scrape_x_comments
from .platforms.tiktok_normal import scrape_tiktok_comments
from .platforms.youtube_normal import (
    collect_youtube_comments,
    extract_youtube_initial_data,
    parse_youtube_dom,
)

logger = logging.getLogger(__name__)


# (platform, page_type) pairs whose URL points at a navigation/aggregator
# surface — timelines, profile feeds, channel home, subreddit landings —
# rather than a single post with replies. Without this gate, scraping these
# pages produces meaningless "comments" stitched from unrelated top-level
# posts (e.g. analyzing x.com/home returns sentiment over ~5 random feed
# tweets as if they were one thread). Frontend auto-start detection
# (content/commentDetector.js) prevents the common entry; this is the
# manual-trigger backstop. Kept narrow on purpose: only page types whose detection
# explicitly means "we found neither a comment DOM nor a known detail-page
# URL" — never a real detail page that just hasn't loaded yet.
NON_ANALYZABLE_AGGREGATOR_PAGE_TYPES: frozenset[tuple[str, str]] = frozenset(
    {
        ("X", "timeline_feed"),
        ("X", "x_other"),
        ("YouTube", "youtube_other"),
        ("TikTok", "profile_or_feed_page"),
        ("TikTok", "tiktok_other"),
        ("Reddit", "reddit_other"),
        ("Bilibili", "bilibili_other"),
        ("LinkedIn", "linkedin_other"),
        ("FacebookComments", "facebook_other"),
        ("InstagramComments", "instagram_other"),
        ("GoogleReviews", "google_other"),
    }
)


def _item_text(item: Any) -> str:
    if isinstance(item, dict):
        return clean_text(item.get("text", ""))
    return clean_text(getattr(item, "text", ""))


def _sample_items(items, limit: int = 3) -> list[str]:
    sample: list[str] = []
    for item in list(items or [])[:limit]:
        sample.append(_item_text(item)[:120])
    return sample


def _log_normal_result(platform: str, page_type: str, stage: str, items, **fields: Any):
    logger.info(
        "[SCRAPER DEBUG][normal_result] platform=%s page_type=%s stage=%s count=%s sample=%s extra=%s",
        platform,
        page_type,
        stage,
        len(items or []),
        _sample_items(items or []),
        fields or {},
    )


def _attach_page_type(items, page_type: str) -> list[dict]:
    result: list[dict] = []
    for item in items:
        data = dict(item) if isinstance(item, dict) else to_simple_dict(item)
        data.setdefault("metadata", {})
        data["metadata"] = dict(data["metadata"])
        data["metadata"]["page_type"] = page_type
        result.append(data)
    return result


def _scrape_bilibili_by_page_type(html: str, page_type: str, max_comments: int):
    if page_type in {"comment_web_component", "legacy_reply_list", "video_page"}:
        items = scrape_bilibili_comments(html, max_comments=max_comments)
        if not items and page_type == "video_page":
            items = scrape_generic_comments(html, max_comments=max_comments)
            _log_normal_result("Bilibili", page_type, "video_fallback_generic", items)
        else:
            _log_normal_result("Bilibili", page_type, "primary_bilibili", items)
        return items

    items = scrape_generic_comments(html, max_comments=max_comments)
    if not items:
        items = scrape_bilibili_comments(html, max_comments=max_comments)
        _log_normal_result("Bilibili", page_type, "generic_then_bilibili", items)
    else:
        _log_normal_result("Bilibili", page_type, "generic_primary", items)
    return items


def _scrape_x_by_page_type(html: str, page_url: str, page_type: str, max_comments: int):
    if page_type in {"status_thread", "status_page", "timeline_feed"}:
        items = scrape_x_comments(html, page_url=page_url, max_comments=max_comments)
        if not items and page_type != "timeline_feed":
            items = scrape_generic_comments(html, max_comments=max_comments)
            _log_normal_result("X", page_type, "x_then_generic", items)
        else:
            _log_normal_result("X", page_type, "x_primary", items)
        return items

    items = scrape_generic_comments(html, max_comments=max_comments)
    if not items:
        items = scrape_x_comments(html, page_url=page_url, max_comments=max_comments)
        _log_normal_result("X", page_type, "generic_then_x", items)
    else:
        _log_normal_result("X", page_type, "generic_primary", items)
    return items


def _has_tiktok_comment_dom_markers(html: str) -> bool:
    lowered = (html or "").lower()
    return any(
        marker in lowered
        for marker in (
            "divcommentobjectwrapper",
            "commentobjectwrapper",
            "data-e2e=\"comment-item\"",
            "data-e2e='comment-item'",
            "data-e2e=\"comment-list\"",
            "data-e2e='comment-list'",
            "comment-level-1",
            "comment-level-2",
            "comment-username",
            "comment-time",
        )
    )


def _scrape_tiktok_by_page_type(html: str, page_url: str, page_type: str, max_comments: int):
    """
    TikTok should prefer its specialized parser for every TikTok URL.

    Generic fallback is intentionally narrow: use it only for actual video
    comment panels or when the captured DOM contains explicit TikTok comment
    markers. This prevents profile/feed pages from being polluted by video
    captions, buttons, or recommended-card text.
    """
    has_comment_markers = _has_tiktok_comment_dom_markers(html)
    logger.info(
        "[SCRAPER DEBUG][tiktok_dispatch] page_type=%s max_comments=%s html_bytes=%s has_comment_markers=%s",
        page_type,
        max_comments,
        len(html or ""),
        has_comment_markers,
    )

    items = scrape_tiktok_comments(html, page_url=page_url, max_comments=max_comments)
    if items:
        _log_normal_result(
            "TikTok",
            page_type,
            "tiktok_primary",
            items,
            has_comment_markers=has_comment_markers,
        )
        return items

    should_try_generic_fallback = page_type in {"video_page", "video_comment_panel"} or has_comment_markers
    if should_try_generic_fallback:
        generic_items = scrape_generic_comments(html, max_comments=max_comments)
        _log_normal_result(
            "TikTok",
            page_type,
            "tiktok_then_generic",
            generic_items,
            has_comment_markers=has_comment_markers,
            fallback_reason="specialized_parser_empty",
        )
        return generic_items

    _log_normal_result(
        "TikTok",
        page_type,
        "tiktok_empty_no_generic_fallback",
        [],
        has_comment_markers=has_comment_markers,
        fallback_reason="no_comment_panel_markers",
    )
    return []


def _scrape_linkedin_by_page_type(html: str, page_url: str, page_type: str, max_comments: int):
    items = scrape_linkedin_comments(html, page_url=page_url, max_comments=max_comments)
    _log_normal_result("LinkedIn", page_type, "linkedin_primary", items)
    return items


def _scrape_youtube_by_page_type(html: str, page_type: str, max_comments: int):
    logger.info(
        "[YT DEBUG][normal_dispatch] page_type=%s max_comments=%s html_bytes=%s",
        page_type,
        max_comments,
        len(html or ""),
    )

    if page_type in {"video_initial_data", "video_comment_threads", "video_watch_page"}:
        payload = extract_youtube_initial_data(html)
        logger.info(
            "[YT DEBUG][normal_dispatch] initial_data_found=%s page_type=%s",
            bool(payload),
            page_type,
        )

        if payload:
            raw_items = collect_youtube_comments(payload)
            deduped_items = dedupe_comments(raw_items)
            logger.info(
                "[YT DEBUG][normal_dispatch] initial_data_counts raw=%s deduped=%s sample=%s",
                len(raw_items),
                len(deduped_items),
                [getattr(x, "text", "")[:120] for x in deduped_items[:3]],
            )
            if deduped_items:
                ranked = apply_rank(deduped_items[:max_comments])
                logger.info(
                    "[YT DEBUG][normal_dispatch] returning_source=ytInitialData final_count=%s",
                    len(ranked),
                )
                _log_normal_result("YouTube", page_type, "ytInitialData", ranked)
                return ranked

        dom_items = parse_youtube_dom(html, max_comments)
        logger.info(
            "[YT DEBUG][normal_dispatch] returning_source=dom_fallback final_count=%s",
            len(dom_items),
        )
        _log_normal_result("YouTube", page_type, "dom_fallback", dom_items)
        return dom_items

    dom_items = parse_youtube_dom(html, max_comments)
    logger.info(
        "[YT DEBUG][normal_dispatch] page_type=%s returning_source=dom_only final_count=%s",
        page_type,
        len(dom_items),
    )
    _log_normal_result("YouTube", page_type, "dom_only", dom_items)
    return dom_items


def _scrape_reddit_by_page_type(html: str, page_url: str, page_type: str, max_comments: int):
    if page_type in {"shreddit_thread", "legacy_dom_thread", "post_page", "comment_thread"}:
        items = merge_reddit_basic_sources(html, page_url, max_comments=max_comments)
        _log_normal_result("Reddit", page_type, "merge_sources", items)
        return items

    dom_items = scrape_reddit_dom_comments(html, max_comments=max_comments)
    if dom_items:
        _log_normal_result("Reddit", page_type, "dom_primary", dom_items)
        return dom_items
    items = merge_reddit_basic_sources(html, page_url, max_comments=max_comments)
    _log_normal_result("Reddit", page_type, "dom_then_merge", items)
    return items


def _scrape_google_reviews_by_page_type(html: str, page_type: str, max_comments: int):
    if page_type in {"maps_review_panel", "review_lookup_page"}:
        items = scrape_google_reviews_comments(html, max_comments=max_comments)
        if not items:
            items = scrape_generic_comments(html, max_comments=max_comments)
            _log_normal_result("GoogleReviews", page_type, "google_then_generic", items)
        else:
            _log_normal_result("GoogleReviews", page_type, "google_primary", items)
        return items

    items = scrape_generic_comments(html, max_comments=max_comments)
    if not items:
        items = scrape_google_reviews_comments(html, max_comments=max_comments)
        _log_normal_result("GoogleReviews", page_type, "generic_then_google", items)
    else:
        _log_normal_result("GoogleReviews", page_type, "generic_primary", items)
    return items


def _scrape_amazon_by_page_type(html: str, page_url: str, page_type: str, max_comments: int):
    items = scrape_amazon_reviews(
        html,
        max_comments=max_comments,
        page_url=page_url,
        fetch_html=fetch_html,
        # Amazon basic mode now stays on the currently loaded DOM instead of
        # hopping to the "see more reviews" page. This keeps the flow fast and
        # aligned with what the user can actually see on the product page.
        follow_review_pages=False,
        max_review_pages=1,
    )
    _log_normal_result("AmazonReviews", page_type, "amazon_current_dom_only", items)
    return items


def _scrape_bestbuy_by_page_type(html: str, page_url: str, page_type: str, max_comments: int):
    items = scrape_bestbuy_reviews_comments(html, max_comments=max_comments, page_url=page_url)
    if not items and page_type != "bestbuy_product_page":
        # Fast fallback: BestBuy product pages exceed 2.8 MB of HTML and
        # the full generic engagement-probe path takes ~150 s wall-clock
        # because it scores every repeating subtree on the page (nav
        # menus, breadcrumbs, promotional widgets, comparison rails…).
        # BestBuy emits JSON-LD review payloads by default, so the
        # structured-only path returns review data in seconds. Falling
        # back to it instead of the full generic path was the difference
        # between a 2.5-minute wait and a sub-5-second result on a real
        # captured 2.85 MB page.
        items = scrape_generic_structured_only(html, max_comments=max_comments)
        _log_normal_result("BestBuy", page_type, "bestbuy_then_generic_structured", items)
    else:
        _log_normal_result("BestBuy", page_type, "bestbuy_primary", items)
    return items


def _scrape_booking_by_page_type(html: str, page_type: str, max_comments: int):
    items = scrape_booking_reviews_comments(html, max_comments=max_comments)
    if not items:
        items = scrape_generic_comments(html, max_comments=max_comments)
        _log_normal_result("BookingReviews", page_type, "booking_then_generic", items)
    else:
        _log_normal_result("BookingReviews", page_type, "booking_primary", items)
    return items


def _scrape_facebook_by_page_type(html: str, page_url: str, page_type: str, max_comments: int):
    items = scrape_facebook_comments(html, page_url=page_url, max_comments=max_comments)
    if not items and page_type in {"facebook_comment_thread", "facebook_post_page"}:
        items = scrape_generic_comments(html, max_comments=max_comments)
        _log_normal_result("FacebookComments", page_type, "facebook_then_generic", items)
    else:
        _log_normal_result("FacebookComments", page_type, "facebook_primary", items)
    return items


def _scrape_instagram_by_page_type(html: str, page_url: str, page_type: str, max_comments: int):
    items = scrape_instagram_comments(html, page_url=page_url, max_comments=max_comments)
    if not items and page_type in {"instagram_comment_thread", "instagram_post_page"}:
        items = scrape_generic_comments(html, max_comments=max_comments)
        _log_normal_result("InstagramComments", page_type, "instagram_then_generic", items)
    else:
        _log_normal_result("InstagramComments", page_type, "instagram_primary", items)
    return items


def _scrape_agoda_by_page_type(html: str, page_url: str, page_type: str, max_comments: int):
    items = scrape_agoda_reviews_comments(html, max_comments=max_comments, page_url=page_url)
    if not items:
        items = scrape_generic_comments(html, max_comments=max_comments)
        _log_normal_result("AgodaReviews", page_type, "agoda_then_generic", items)
    else:
        _log_normal_result("AgodaReviews", page_type, "agoda_primary", items)
    return items


def _scrape_generic_by_page_type(html: str, page_type: str, max_comments: int):
    # Generic currently has a single parser, but we still branch by page type so
    # known page classes are explicit in the normal-mode dispatch flow and can
    # be specialized incrementally without changing the public entrypoint again.
    items = scrape_generic_comments(html, max_comments=max_comments)
    _log_normal_result("Generic", page_type, "generic_primary", items)
    return items


def scrape_normal(html: str, page_url: str, max_comments: int = 50) -> list[dict]:
    """Normal-mode dispatch — parse the supplied HTML for comments.

    Detects the platform from ``page_url`` and the page type from
    ``html``, then routes to the matching ``_scrape_<platform>_by_page_type``
    helper. The page-type granularity is what lets the same
    ``scrape_normal`` entry handle e.g. a YouTube video detail page
    vs a YouTube channel landing — only the former produces comments.

    Returns an empty list when ``(platform, page_type)`` is in the
    :data:`NON_ANALYZABLE_AGGREGATOR_PAGE_TYPES` set (timeline feeds,
    channel homes, subreddit indexes — anywhere "comment-shaped" DOM
    nodes are actually unrelated top-level posts). Falls through to
    the generic parser when no platform-specific path applies.
    """
    platform = detect_platform(page_url)
    page_type = detect_normal_page_type(platform, page_url, html)
    logger.info(
        "[SCRAPER DEBUG][dispatch] platform=%s page_type=%s url=%s",
        platform,
        page_type,
        page_url,
    )

    if (platform, page_type) in NON_ANALYZABLE_AGGREGATOR_PAGE_TYPES:
        logger.info(
            "[SCRAPER DEBUG][non_analyzable_aggregator] platform=%s page_type=%s url=%s",
            platform,
            page_type,
            page_url,
        )
        return []

    if platform == "YouTube":
        items = _scrape_youtube_by_page_type(html, page_type, max_comments)
        logger.info(
            "[YT DEBUG][scrape_normal_done] platform=%s page_type=%s final_count=%s sample=%s",
            platform,
            page_type,
            len(items),
            [
                dict(x).get("text", "")[:120] if isinstance(x, dict) else getattr(x, "text", "")[:120]
                for x in items[:3]
            ],
        )
        return _attach_page_type(items, page_type)

    if platform == "X":
        items = _scrape_x_by_page_type(html, page_url, page_type, max_comments)
        return _attach_page_type(items, page_type)

    if platform == "TikTok":
        items = _scrape_tiktok_by_page_type(html, page_url, page_type, max_comments)
        return _attach_page_type(items, page_type)

    if platform == "LinkedIn":
        items = _scrape_linkedin_by_page_type(html, page_url, page_type, max_comments)
        return _attach_page_type(items, page_type)

    if platform == "Bilibili":
        items = _scrape_bilibili_by_page_type(html, page_type, max_comments)
        return _attach_page_type(items, page_type)

    if platform == "Reddit":
        items = _scrape_reddit_by_page_type(html, page_url, page_type, max_comments)
        return _attach_page_type(items, page_type)

    if platform == "GoogleReviews":
        items = _scrape_google_reviews_by_page_type(html, page_type, max_comments)
        return _attach_page_type(items, page_type)

    if platform == "AmazonReviews":
        items = _scrape_amazon_by_page_type(html, page_url, page_type, max_comments)
        return _attach_page_type(items, page_type)

    if platform == "BestBuy":
        items = _scrape_bestbuy_by_page_type(html, page_url, page_type, max_comments)
        return _attach_page_type(items, page_type)

    if platform == "BookingReviews":
        items = _scrape_booking_by_page_type(html, page_type, max_comments)
        return _attach_page_type(items, page_type)

    if platform == "FacebookComments":
        items = _scrape_facebook_by_page_type(html, page_url, page_type, max_comments)
        return _attach_page_type(items, page_type)

    if platform == "InstagramComments":
        items = _scrape_instagram_by_page_type(html, page_url, page_type, max_comments)
        return _attach_page_type(items, page_type)

    if platform == "AgodaReviews":
        items = _scrape_agoda_by_page_type(html, page_url, page_type, max_comments)
        return _attach_page_type(items, page_type)

    items = _scrape_generic_by_page_type(html, page_type, max_comments)
    return _attach_page_type(items, page_type)


__all__ = [
    "scrape_normal",
    "extract_youtube_initial_data",
    "collect_youtube_comments",
    "parse_youtube_dom",
    "scrape_x_comments",
    "scrape_tiktok_comments",
    "scrape_linkedin_comments",
    "scrape_reddit_comments",
    "scrape_reddit_dom_comments",
    "scrape_bilibili_comments",
    "scrape_google_reviews_comments",
    "scrape_amazon_reviews",
    "scrape_bestbuy_reviews_comments",
    "scrape_booking_reviews_comments",
    "scrape_facebook_comments",
    "scrape_instagram_comments",
    "scrape_agoda_reviews_comments",
    "scrape_generic_comments",
]
