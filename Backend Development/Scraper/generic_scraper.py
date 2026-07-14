"""
Unified public scraper entrypoint.

`main.py` should only import from this module.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup

from .utils.scraper_utils import (
    detect_platform,
    fetch_html,
    extract_page_title,
    default_content_category,
)
from .utils.page_analyzability import is_non_analyzable_host
from .normal.scraper_normal import (
    scrape_normal as scrape_comments_normal,
    scrape_generic_comments,
    scrape_agoda_reviews_comments,
    scrape_bilibili_comments,
    scrape_bestbuy_reviews_comments,
    scrape_google_reviews_comments,
    scrape_amazon_reviews,
    scrape_booking_reviews_comments,
    scrape_facebook_comments,
    scrape_instagram_comments,
    scrape_linkedin_comments,
    scrape_reddit_dom_comments,
    scrape_x_comments,
    extract_youtube_initial_data,
    collect_youtube_comments,
)
from .normal.detection.page_types import detect_normal_page_type
from .deep.scraper_deep import scrape_deep as scrape_comments_deep

logger = logging.getLogger(__name__)


def _scraper_debug(stage: str, **fields: Any):
    logger.info("[SCRAPER DEBUG][%s] %s", stage, fields)


def _return_readiness(payload: dict[str, Any]) -> dict[str, Any]:
    _scraper_debug(
        "readiness_result",
        platform=payload.get("platform"),
        page_type=payload.get("page_type"),
        loaded_comment_count=payload.get("loaded_comment_count"),
        recommended_action=payload.get("recommended_action"),
        message=payload.get("message"),
    )
    return payload


def _inspect_review_widget_state(html: str, soup: BeautifulSoup) -> dict[str, Any]:
    html_lower = (html or "").lower()
    page_text = soup.get_text(" ", strip=True).lower()

    widget_markers: list[str] = []
    if "bazaarvoice" in html_lower or "bazaarvoice" in page_text:
        widget_markers.append("bazaarvoice")
    if "authentic reviews" in page_text:
        widget_markers.append("authentic_reviews")
    if "rating snapshot" in page_text:
        widget_markers.append("rating_snapshot")
    if "overall rating" in page_text:
        widget_markers.append("overall_rating")
    if "review this product" in page_text:
        widget_markers.append("review_this_product")
    if "relevancy info" in page_text:
        widget_markers.append("relevancy_info")
    if soup.select_one("[class*='bv-' i], [id*='bv-' i], [data-bv-show]"):
        widget_markers.append("bv_dom_marker")

    summary_markers: list[str] = []
    if any(token in page_text for token in ("rating snapshot", "overall rating", "review this product")):
        summary_markers.append("review_summary_shell")
    if "sort by" in page_text:
        summary_markers.append("sort_by")
    if "reviews" in page_text and any(char.isdigit() for char in page_text):
        summary_markers.append("review_count_text")

    item_markers: list[str] = []
    if soup.find("time"):
        item_markers.append("time_tag")
    if soup.find(string=lambda s: isinstance(s, str) and bool(s.strip()) and "days ago" in s.lower()):
        item_markers.append("relative_time_text")
    if soup.find(string=lambda s: isinstance(s, str) and bool(s.strip()) and "1 - " in s.lower() and "reviews" in s.lower()):
        item_markers.append("review_range_text")
    if soup.select_one("[class*='review-title' i], [data-testid*='reviewTitle' i], [itemprop='headline']"):
        item_markers.append("review_title_node")
    if soup.select_one("[itemprop='author'], [class*='review-author' i], [class*='author' i]"):
        item_markers.append("review_author_node")

    return {
        "widget_detected": bool(widget_markers),
        "summary_shell_detected": bool(summary_markers),
        "item_marker_detected": bool(item_markers),
        "widget_markers": widget_markers[:6],
        "summary_markers": summary_markers[:6],
        "item_markers": item_markers[:6],
    }


def _count_based_readiness(
    *,
    platform: str,
    page_type: str,
    loaded_count: int,
    min_desired_comments: int,
    zero_message: str,
    low_message: str,
    limited_message: str,
    ready_message: str,
    low_threshold: int = 10,
    low_action: str = "scroll_more",
    widget_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "mode": "basic",
        "platform": platform,
        "page_type": page_type,
        "loaded_comment_count": loaded_count,
    }
    if widget_state is not None:
        payload["widget_state"] = widget_state

    if loaded_count == 0:
        payload.update(
            {
                "recommended_action": "comments_not_ready",
                "message": zero_message,
            }
        )
    elif loaded_count < low_threshold:
        payload.update(
            {
                "recommended_action": low_action,
                "message": low_message,
            }
        )
    elif loaded_count < min_desired_comments:
        payload.update(
            {
                "recommended_action": "limited_but_usable",
                "message": limited_message,
            }
        )
    else:
        payload.update(
            {
                "recommended_action": "ready",
                "message": ready_message,
            }
        )
    return _return_readiness(payload)


def inspect_page_comment_readiness(
    html: str,
    page_url: str,
    min_desired_comments: int = 50,
) -> dict[str, Any]:
    """Pre-flight check the backend runs before invoking the scraper.

    Inspects the supplied raw HTML, asks "is this page actually
    analyzable, and roughly how many comments are visible today?" and
    returns a structured ``{mode, recommended_action, message,
    loaded_comment_count, ...}`` dict consumed by both the FastAPI
    layer (to short-circuit on non-analyzable hosts before spinning up
    Playwright) and the extension popup (to display "Basic Analysis
    can run now" / "Try Deep Analysis for better coverage" hints).

    ``min_desired_comments`` controls the boundary between
    ``"ready"`` and ``"limited_but_usable"`` in the response — only
    affects messaging, not whether scraping proceeds.
    """
    platform = detect_platform(page_url)
    page_type = detect_normal_page_type(platform, page_url, html)

    _scraper_debug(
        "readiness_start",
        platform=platform,
        page_type=page_type,
        url=page_url,
        html_bytes=len(html or ""),
    )

    # Earliest gate: hosts that are structurally document / code /
    # canvas editors with no user-comment surface. Catching them here
    # short-circuits the generic smart-detect path that would otherwise
    # treat CodeMirror token <span>s, Notion blocks, or Figma layers
    # as a comment list and feed gibberish to the LLM. Definitive — if
    # this fires, basic analysis won't run regardless of platform.
    blocked, host_fragment = is_non_analyzable_host(page_url)
    if blocked:
        _scraper_debug(
            "readiness_blocked_host",
            platform=platform,
            page_type=page_type,
            url=page_url,
            matched_host_fragment=host_fragment,
        )
        return _return_readiness({
            "mode": "basic",
            "platform": platform,
            "page_type": page_type,
            "loaded_comment_count": 0,
            "recommended_action": "not_analyzable",
            "message": (
                f"This page is on {host_fragment}, which is a document "
                "or code editor without a user-comment surface. Try a "
                "page with visible user comments (YouTube, Reddit, "
                "Amazon, Booking, …) instead."
            ),
            "non_analyzable": {
                "reason": "blocked_host",
                "matched_host_fragment": host_fragment,
            },
        })

    if str(platform).lower() == "tiktok":
        # TikTok preflight is intentionally cheap. The basic-mode scrape that
        # follows in main.py runs the same specialized parser and then
        # _sync_basic_fetch_diagnostic rewrites this payload with the real
        # counts. Running the parser twice on long comment panels was a
        # measurable CPU waste, so we now defer to that post-scrape step.
        return _return_readiness({
            "mode": "basic",
            "platform": platform,
            "page_type": page_type,
            "loaded_comment_count": 0,
            "recommended_action": "deferred_to_scrape",
            "message": "TikTok readiness is derived from the actual basic-mode scrape result.",
            "widget_state": {
                "widget_detected": False,
                "summary_shell_detected": False,
                "item_marker_detected": False,
                "widget_markers": [],
                "summary_markers": [],
                "item_markers": [],
            },
            "deferred": True,
        })

    if platform == "YouTube":
        payload = extract_youtube_initial_data(html)
        items = []

        logger.info(
            "[YT DEBUG][readiness] page_type=%s initial_data_found=%s has_thread_renderer=%s has_view_model=%s has_comment_renderer=%s",
            page_type,
            bool(payload),
            "ytd-comment-thread-renderer" in (html or ""),
            "ytd-comment-view-model" in (html or ""),
            "ytd-comment-renderer" in (html or ""),
        )

        if page_type in {"video_initial_data", "video_comment_threads", "video_watch_page"} and payload:
            items = collect_youtube_comments(payload)
            logger.info(
                "[YT DEBUG][readiness] initial_data_comment_count=%s",
                len(items),
            )

        loaded_count = len(items)

        if loaded_count == 0:
            soup = BeautifulSoup(html, "html.parser")
            dom_threads = soup.select(
                "ytd-comment-thread-renderer, ytd-comment-view-model, ytd-comment-renderer"
            )
            loaded_count = len(dom_threads)
            logger.info(
                "[YT DEBUG][readiness] dom_thread_count=%s",
                loaded_count,
            )

        logger.info(
            "[YT DEBUG][readiness_done] loaded_count=%s min_desired=%s",
            loaded_count,
            min_desired_comments,
        )

        if loaded_count == 0:
            return _return_readiness({
                "mode": "basic",
                "platform": "YouTube",
                "page_type": page_type,
                "loaded_comment_count": 0,
                "recommended_action": "comments_not_ready",
                "message": "No visible comments are loaded yet. Scroll down to the comments section or use Deep Comment Analysis.",
            })
        if loaded_count < 20:
            return _return_readiness({
                "mode": "basic",
                "platform": "YouTube",
                "page_type": page_type,
                "loaded_comment_count": loaded_count,
                "recommended_action": "scroll_more",
                "message": f"Only {loaded_count} YouTube comments are currently loaded. Scroll further down for better Basic Analysis, or use Deep Comment Analysis.",
            })
        if loaded_count < min_desired_comments:
            return _return_readiness({
                "mode": "basic",
                "platform": "YouTube",
                "page_type": page_type,
                "loaded_comment_count": loaded_count,
                "recommended_action": "limited_but_usable",
                "message": f"{loaded_count} YouTube comments are currently loaded. Basic Analysis can run now, but more scrolling may improve coverage.",
            })
        return _return_readiness({
            "mode": "basic",
            "platform": "YouTube",
            "page_type": page_type,
            "loaded_comment_count": loaded_count,
            "recommended_action": "ready",
            "message": f"{loaded_count} YouTube comments are currently loaded. Basic Analysis is ready.",
        })

    if platform == "X":
        items = scrape_x_comments(html, page_url=page_url, max_comments=min_desired_comments)
        loaded_count = len(items)

        return _count_based_readiness(
            platform="X",
            page_type=page_type,
            loaded_count=loaded_count,
            min_desired_comments=min_desired_comments,
            zero_message="No visible X replies are currently loaded. Open a post thread and scroll through replies before Basic Analysis.",
            low_message=f"Only {loaded_count} X replies are currently visible. Scroll further down the thread for better Basic Analysis coverage.",
            limited_message=f"{loaded_count} X replies are currently visible. Basic Analysis can run now, but more scrolling may improve coverage.",
            ready_message=f"{loaded_count} X replies are currently visible. Basic Analysis is ready.",
        )

    if platform == "LinkedIn":
        items = scrape_linkedin_comments(html, page_url=page_url, max_comments=min_desired_comments)
        loaded_count = len(items)

        return _count_based_readiness(
            platform="LinkedIn",
            page_type=page_type,
            loaded_count=loaded_count,
            min_desired_comments=min_desired_comments,
            zero_message="No visible LinkedIn comments were extracted from the captured DOM. Scroll or expand the comment section, then try again.",
            low_message=f"{loaded_count} LinkedIn comments are currently visible. Basic Analysis can run now, but coverage may be limited.",
            limited_message=f"{loaded_count} LinkedIn comments are currently visible. Basic Analysis can run now, but more scrolling may improve coverage.",
            ready_message=f"{loaded_count} LinkedIn comments are currently visible. Basic Analysis is ready.",
            low_action="limited_but_usable",
        )

    if platform == "Bilibili":
        if page_type in {"comment_web_component", "legacy_reply_list", "video_page"}:
            items = scrape_bilibili_comments(html, max_comments=min_desired_comments)
            if not items:
                items = scrape_generic_comments(html, max_comments=min_desired_comments)
        else:
            items = scrape_generic_comments(html, max_comments=min_desired_comments)
            if not items:
                items = scrape_bilibili_comments(html, max_comments=min_desired_comments)
        loaded_count = len(items)

        return _count_based_readiness(
            platform="Bilibili",
            page_type=page_type,
            loaded_count=loaded_count,
            min_desired_comments=min_desired_comments,
            zero_message="No visible Bilibili comments are currently loaded. Scroll to the comment section and expand replies before Basic Analysis.",
            low_message=f"Only {loaded_count} Bilibili comments are currently visible. Scroll further or expand replies for better Basic Analysis.",
            limited_message=f"{loaded_count} Bilibili comments are currently visible. Basic Analysis can run now, but more scrolling may improve coverage.",
            ready_message=f"{loaded_count} Bilibili comments are currently visible. Basic Analysis is ready.",
            low_threshold=20,
        )

    if platform == "Reddit":
        items = scrape_reddit_dom_comments(html, max_comments=min_desired_comments)
        loaded_count = len(items)

        return _count_based_readiness(
            platform="Reddit",
            page_type=page_type,
            loaded_count=loaded_count,
            min_desired_comments=min_desired_comments,
            zero_message="No visible Reddit comments are currently loaded. Expand the thread and scroll further before Basic Analysis.",
            low_message=f"Only {loaded_count} Reddit comments are currently visible. Scroll further or expand more replies for better Basic Analysis.",
            limited_message=f"{loaded_count} Reddit comments are currently visible. Basic Analysis can run now, but more scrolling may improve coverage.",
            ready_message=f"{loaded_count} Reddit comments are currently visible. Basic Analysis is ready.",
            low_threshold=20,
        )

    if platform == "GoogleReviews":
        if page_type in {"maps_review_panel", "review_lookup_page"}:
            items = scrape_google_reviews_comments(html, max_comments=min_desired_comments)
            if not items:
                items = scrape_generic_comments(html, max_comments=min_desired_comments)
        else:
            items = scrape_generic_comments(html, max_comments=min_desired_comments)
            if not items:
                items = scrape_google_reviews_comments(html, max_comments=min_desired_comments)
        loaded_count = len(items)

        return _count_based_readiness(
            platform="GoogleReviews",
            page_type=page_type,
            loaded_count=loaded_count,
            min_desired_comments=min_desired_comments,
            zero_message="No visible Google reviews are currently loaded. Open the reviews panel and scroll further before Basic Analysis.",
            low_message=f"Only {loaded_count} Google reviews are currently visible. Scroll the reviews panel for better Basic Analysis coverage.",
            limited_message=f"{loaded_count} Google reviews are currently visible. Basic Analysis can run now, but more scrolling may improve coverage.",
            ready_message=f"{loaded_count} Google reviews are currently visible. Basic Analysis is ready.",
        )

    if platform == "AmazonReviews":
        items = scrape_amazon_reviews(
            html,
            max_comments=min_desired_comments,
            page_url=page_url,
            fetch_html=fetch_html,
            # Keep readiness aligned with the actual basic scrape path: inspect
            # only the reviews already present in the current DOM.
            follow_review_pages=False,
        )
        loaded_count = len(items)

        return _count_based_readiness(
            platform="AmazonReviews",
            page_type=page_type,
            loaded_count=loaded_count,
            min_desired_comments=min_desired_comments,
            zero_message="No visible Amazon reviews are currently loaded. Scroll to the review section and wait for reviews to render before Basic Analysis.",
            low_message=f"Only {loaded_count} Amazon reviews are currently visible. Scroll further for better Basic Analysis coverage.",
            limited_message=f"{loaded_count} Amazon reviews are currently visible. Basic Analysis can run now, but more scrolling may improve coverage.",
            ready_message=f"{loaded_count} Amazon reviews are currently visible. Basic Analysis is ready.",
        )

    if platform == "BookingReviews":
        items = scrape_booking_reviews_comments(html, max_comments=min_desired_comments)
        loaded_count = len(items)

        return _count_based_readiness(
            platform="BookingReviews",
            page_type=page_type,
            loaded_count=loaded_count,
            min_desired_comments=min_desired_comments,
            zero_message="No visible Booking reviews are currently loaded. Open the reviews section and scroll further before Basic Analysis.",
            low_message=f"Only {loaded_count} Booking reviews are currently visible. Scroll further for better Basic Analysis coverage.",
            limited_message=f"{loaded_count} Booking reviews are currently visible. Basic Analysis can run now, but more scrolling may improve coverage.",
            ready_message=f"{loaded_count} Booking reviews are currently visible. Basic Analysis is ready.",
        )

    if platform == "BestBuy":
        items = scrape_bestbuy_reviews_comments(
            html,
            max_comments=min_desired_comments,
            page_url=page_url,
        )
        loaded_count = len(items)

        return _count_based_readiness(
            platform="BestBuy",
            page_type=page_type,
            loaded_count=loaded_count,
            min_desired_comments=min_desired_comments,
            zero_message="No visible BestBuy reviews are currently loaded. Scroll to the reviews section and wait for review cards to render before Basic Analysis.",
            low_message=f"Only {loaded_count} BestBuy reviews are currently visible. Scroll further for better Basic Analysis coverage.",
            limited_message=f"{loaded_count} BestBuy reviews are currently visible. Basic Analysis can run now, but more scrolling may improve coverage.",
            ready_message=f"{loaded_count} BestBuy reviews are currently visible. Basic Analysis is ready.",
        )

    if platform == "FacebookComments":
        items = scrape_facebook_comments(
            html,
            page_url=page_url,
            max_comments=min_desired_comments,
        )
        loaded_count = len(items)

        return _count_based_readiness(
            platform="FacebookComments",
            page_type=page_type,
            loaded_count=loaded_count,
            min_desired_comments=min_desired_comments,
            zero_message="No visible Facebook comments are currently loaded. Open the post comments and scroll before Basic Analysis.",
            low_message=f"Only {loaded_count} Facebook comments are currently visible. Scroll further or expand replies for better Basic Analysis coverage.",
            limited_message=f"{loaded_count} Facebook comments are currently visible. Basic Analysis can run now, but more scrolling may improve coverage.",
            ready_message=f"{loaded_count} Facebook comments are currently visible. Basic Analysis is ready.",
            low_action="limited_but_usable",
        )

    if platform == "InstagramComments":
        items = scrape_instagram_comments(
            html,
            page_url=page_url,
            max_comments=min_desired_comments,
        )
        loaded_count = len(items)

        return _count_based_readiness(
            platform="InstagramComments",
            page_type=page_type,
            loaded_count=loaded_count,
            min_desired_comments=min_desired_comments,
            zero_message="No visible Instagram comments are currently loaded. Open the post comments and scroll before Basic Analysis.",
            low_message=f"Only {loaded_count} Instagram comments are currently visible. Scroll further or expand replies for better Basic Analysis coverage.",
            limited_message=f"{loaded_count} Instagram comments are currently visible. Basic Analysis can run now, but more scrolling may improve coverage.",
            ready_message=f"{loaded_count} Instagram comments are currently visible. Basic Analysis is ready.",
            low_action="limited_but_usable",
        )

    if platform == "AgodaReviews":
        items = scrape_agoda_reviews_comments(
            html,
            max_comments=min_desired_comments,
            page_url=page_url,
        )
        loaded_count = len(items)

        return _count_based_readiness(
            platform="AgodaReviews",
            page_type=page_type,
            loaded_count=loaded_count,
            min_desired_comments=min_desired_comments,
            zero_message="No visible Agoda reviews are currently loaded. Open the reviews section and scroll further before Basic Analysis.",
            low_message=f"Only {loaded_count} Agoda reviews are currently visible. Scroll further for better Basic Analysis coverage.",
            limited_message=f"{loaded_count} Agoda reviews are currently visible. Basic Analysis can run now, but more scrolling may improve coverage.",
            ready_message=f"{loaded_count} Agoda reviews are currently visible. Basic Analysis is ready.",
        )

    items = scrape_generic_comments(html, max_comments=min_desired_comments)
    loaded_count = len(items)

    soup = BeautifulSoup(html, "html.parser")
    widget_state = _inspect_review_widget_state(html, soup)
    load_more_detected = False
    for selector in ("button", "a", "[role='button']"):
        for element in soup.select(selector):
            text = element.get_text(" ", strip=True).lower()
            if any(trigger in text for trigger in ("load more", "show more", "more comments", "view more", "next")):
                load_more_detected = True
                break
        if load_more_detected:
            break

    if loaded_count == 0 and widget_state["widget_detected"]:
        message = "A review widget was detected, but no review items are currently present in the captured DOM."
        if widget_state["summary_shell_detected"] or widget_state["item_marker_detected"]:
            message += " The review summary appears to be loaded before the actual review cards."
        message += " Scroll further, wait for reviews to render, or use Deep Comment Analysis."
        return _return_readiness({
            "mode": "basic",
            "platform": platform,
            "page_type": page_type,
            "loaded_comment_count": 0,
            "recommended_action": "comments_not_ready",
            "message": message,
            "widget_state": widget_state,
        })

    if loaded_count == 0:
        return _return_readiness({
            "mode": "basic",
            "platform": platform,
            "page_type": page_type,
            "loaded_comment_count": 0,
            "recommended_action": "comments_not_ready",
            "message": "No obvious comments are currently loaded in the page DOM. Try scrolling, expanding comments, or use Deep Comment Analysis.",
            "widget_state": widget_state,
        })
    if loaded_count < 10 and load_more_detected:
        return _return_readiness({
            "mode": "basic",
            "platform": platform,
            "page_type": page_type,
            "loaded_comment_count": loaded_count,
            "recommended_action": "try_load_more",
            "message": f"Only {loaded_count} comments are currently visible. This page may require clicking 'Load more' or pagination before Basic Analysis.",
            "widget_state": widget_state,
        })
    if loaded_count < 10 and (page_type == "review_widget_page" or widget_state["widget_detected"]):
        return _return_readiness({
            "mode": "basic",
            "platform": platform,
            "page_type": page_type,
            "loaded_comment_count": loaded_count,
            "recommended_action": "limited_but_usable",
            "message": f"Only {loaded_count} review comments are currently visible in the widget DOM. Basic Analysis can run now, but scrolling or loading more reviews may improve coverage.",
            "widget_state": widget_state,
        })
    if loaded_count < 20:
        return _return_readiness({
            "mode": "basic",
            "platform": platform,
            "page_type": page_type,
            "loaded_comment_count": loaded_count,
            "recommended_action": "scroll_more",
            "message": f"Only {loaded_count} comments are currently visible. Scroll further or use Deep Comment Analysis for broader coverage.",
            "widget_state": widget_state,
        })
    if loaded_count < min_desired_comments:
        return _return_readiness({
            "mode": "basic",
            "platform": platform,
            "page_type": page_type,
            "loaded_comment_count": loaded_count,
            "recommended_action": "limited_but_usable",
            "message": f"{loaded_count} comments are currently visible. Basic Analysis can run now, but Deep Analysis may capture more.",
            "widget_state": widget_state,
        })
    return _return_readiness({
        "mode": "basic",
        "platform": platform,
        "page_type": page_type,
        "loaded_comment_count": loaded_count,
        "recommended_action": "ready",
        "message": f"{loaded_count} comments are currently visible. Basic Analysis is ready.",
    })


def scrape_comments_to_payload(
    page_url: str,
    max_comments: int = 100,
    timeout: int = 20,
    language: str | None = None,
) -> dict[str, Any]:
    platform = detect_platform(page_url)
    html = fetch_html(page_url, timeout=timeout)
    title = extract_page_title(html) or page_url

    comments = scrape_comments_deep(page_url, max_comments=max_comments)
    total_comments = len(comments)
    total_likes = sum(int(comment.get("likes") or 0) for comment in comments)

    payload = {
        "analysis_context": {
            "platform": platform,
            "content_title": title,
            "content_category": default_content_category(platform),
        },
        "comments": comments,
        "aggregate_signals": {
            "total_comments": total_comments,
            "total_likes": total_likes,
            "avg_likes_per_comment": round(total_likes / total_comments, 2) if total_comments else 0.0,
        },
        "source_url": page_url,
    }
    if language:
        payload["analysis_context"]["language"] = language
    return payload


def save_payload(payload: dict[str, Any], output_path: str | Path) -> None:
    path = Path(output_path)
    path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        print('Usage: python generic_scraper.py "<url>" [output_json_path]')
        raise SystemExit(1)

    url = sys.argv[1]
    output_path = (
        Path(sys.argv[2])
        if len(sys.argv) > 2
        else Path(__file__).resolve().parent.parent / "generic_scrape_result.json"
    )

    result = scrape_comments_to_payload(url)
    save_payload(result, output_path)
    print(f"Saved {len(result['comments'])} comments to {output_path}")
