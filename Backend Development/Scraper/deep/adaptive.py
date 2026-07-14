"""Adaptive deep-mode scraping loop.

Sits between the normal-mode scraper and the heavier Playwright /
Apify strategies. For platforms that expose comments via XHR JSON
responses (rather than only via DOM), this module drives an
iterative loop that:

1. Calls ``scrape_normal`` to harvest whatever the static DOM offers.
2. Listens for and parses XHR responses whose URLs match
   :data:`COMMENT_RESPONSE_MARKERS` (``comment``, ``reply``,
   ``review``, ...).
3. Stops once the user-requested ``max_comments`` is met or no new
   responses arrive after several rounds.

The loop checks ``cancel_event`` at each round boundary so user
cancellation propagates as :class:`AnalysisCancelledError` without
waiting for the next network response to land.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from Model.models.schemas import AnalysisCancelledError

from ..config.scraper_models import CommentItem, DEFAULT_HEADERS, FALLBACK_USER_AGENTS, PLAYWRIGHT_TIMEOUT
from ..normal.scraper_normal import scrape_normal
from ..utils.scraper_utils import (
    apply_rank,
    clean_text,
    dedupe_comments,
    looks_like_comment,
    normalize_timestamp,
    parse_compact_number,
)

logger = logging.getLogger(__name__)

COMMENT_RESPONSE_MARKERS = (
    "comment",
    "comments",
    "reply",
    "replies",
    "review",
    "reviews",
    "feedback",
    "discussion",
    "/x/v2/reply",
)

TEXT_KEYS = (
    "message",
    "text",
    "comment",
    "body",
    "reviewText",
    "review_text",
    "contentText",
    "description",
)

LIKE_KEYS = (
    "like",
    "likes",
    "like_count",
    "likeCount",
    "voteCount",
    "score",
    "upvotes",
    "helpful",
    "helpfulVoteCount",
)

TIME_KEYS = (
    "ctime",
    "time",
    "timestamp",
    "created_at",
    "createdAt",
    "date",
    "publishedAt",
    "submissionTime",
)

ID_KEYS = (
    "rpid",
    "id",
    "comment_id",
    "commentId",
    "reviewId",
    "cid",
)


@dataclass(slots=True)
class AdaptiveScrapeResult:
    items: list[CommentItem] = field(default_factory=list)
    strategy: str = "none"
    blocked_reason: str | None = None
    signals: dict[str, Any] = field(default_factory=dict)


def _check_cancelled(cancel_event, stage: str) -> None:
    if cancel_event and cancel_event.is_set():
        logger.info("[ADAPTIVE SCRAPER][cancelled] %s", {"checkpoint": stage})
        raise AnalysisCancelledError("Analysis task was cancelled by the user.")


def scrape_adaptive_comments(
    page_url: str,
    max_comments: int,
    platform: str = "Generic",
    cancel_event=None,
    raw_html: str | None = None,
    seed_count: int = 0,
) -> AdaptiveScrapeResult:
    _check_cancelled(cancel_event, "adaptive_start")
    if max_comments <= 0:
        return AdaptiveScrapeResult()

    items: list[CommentItem] = []
    # Skip the raw_html_dom branch entirely when seeds were already
    # extracted from the same raw_html upstream (main.py / scrape_deep).
    # Re-parsing here would only rebuild items dedupe will collapse —
    # multi-MB SPA HTML costs 20–50s to walk, and the early-return
    # success_threshold this branch was designed to hit was already
    # evaluated by scrape_deep before this call. Falling through to the
    # network/DOM probe is the only path that adds new comments.
    if raw_html and seed_count == 0:
        _check_cancelled(cancel_event, "raw_html_dom_before_parse")
        dom_items = _normal_dicts_to_items(scrape_normal(raw_html, page_url, max_comments), default_source="raw_html_dom")
        _check_cancelled(cancel_event, "raw_html_dom_after_parse")
        items = dedupe_comments(items + dom_items)
        if len(items) >= _success_threshold(max_comments):
            return AdaptiveScrapeResult(items=apply_rank(items[:max_comments]), strategy="raw_html_dom")

    _check_cancelled(cancel_event, "network_dom_before_start")
    network_result = _scrape_network_json_and_dom(page_url, max_comments, platform, cancel_event=cancel_event)
    _check_cancelled(cancel_event, "network_dom_after_done")
    items = dedupe_comments(items + network_result.items)
    strategy = network_result.strategy if network_result.items else "none"

    if items:
        return AdaptiveScrapeResult(
            items=apply_rank(items[:max_comments]),
            strategy=strategy,
            blocked_reason=network_result.blocked_reason,
            signals=network_result.signals,
        )

    return network_result


def adaptive_result_is_sufficient(items: list[CommentItem], max_comments: int) -> bool:
    return len(items) >= _success_threshold(max_comments)


def _success_threshold(max_comments: int) -> int:
    if max_comments <= 20:
        return max_comments
    return min(max_comments, max(30, int(max_comments * 0.75)))


def _scrape_network_json_and_dom(
    page_url: str,
    max_comments: int,
    platform: str,
    cancel_event=None,
) -> AdaptiveScrapeResult:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return AdaptiveScrapeResult(blocked_reason="playwright_not_installed")

    start = time.time()
    captured_items: list[CommentItem] = []
    response_count = 0
    comment_response_count = 0
    comment_response_urls: list[str] = []
    dom_probe_count = 0
    blocked_reason: str | None = None

    def on_response(response) -> None:
        nonlocal response_count, comment_response_count, captured_items
        response_count += 1
        if len(captured_items) >= max_comments:
            return
        url = (response.url or "").lower()
        if not _looks_like_comment_response_url(url):
            return
        comment_response_urls.append(response.url)
        try:
            content_type = (response.headers or {}).get("content-type", "").lower()
            if "json" not in content_type and not any(marker in url for marker in COMMENT_RESPONSE_MARKERS):
                return
            payload = response.json()
        except Exception:
            return

        comment_response_count += 1
        extracted = extract_comment_items_from_json(
            payload,
            max_comments=max_comments - len(captured_items),
            platform=platform,
            source_url=response.url,
        )
        if extracted:
            captured_items = dedupe_comments(captured_items + extracted)[:max_comments]

    try:
        with sync_playwright() as pw:
            _check_cancelled(cancel_event, "network_dom_before_launch")
            browser = pw.chromium.launch(
                headless=True,
                args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
            )
            _check_cancelled(cancel_event, "network_dom_after_launch")
            page = browser.new_page(
                user_agent=DEFAULT_HEADERS["User-Agent"],
                viewport={"width": 1440, "height": 1200},
                extra_http_headers={"Accept-Language": DEFAULT_HEADERS.get("Accept-Language", "en-US,en;q=0.9")},
            )
            page.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
            page.on("response", on_response)
            _check_cancelled(cancel_event, "network_dom_before_goto")
            page.goto(page_url, wait_until="domcontentloaded", timeout=60000)
            _check_cancelled(cancel_event, "network_dom_after_goto")
            page.wait_for_timeout(2500)
            _check_cancelled(cancel_event, "network_dom_after_initial_wait")

            blocked_reason = _detect_blocked_page(page)
            if blocked_reason:
                browser.close()
                return AdaptiveScrapeResult(
                    blocked_reason=blocked_reason,
                    signals={"response_count": response_count, "comment_response_count": comment_response_count},
                )

            max_rounds = _resolve_scroll_rounds(max_comments)
            # No-growth early-stop bookkeeping. The strategy collects items
            # from two sources: XHR responses captured by `on_response` (the
            # primary signal — most sites stream comments in JSON), and DOM
            # probes that fire every 4 rounds. Pre-fix this loop ran all
            # `max_rounds` rounds regardless of progress, burning 25–40s
            # whenever a page neither matched the XHR pattern nor exposed
            # new content in the DOM.
            #
            # Bail-out requires BOTH:
            #   - 4 consecutive rounds without `captured_items` growth
            #   - at least one DOM probe to have already fired
            # The probe-fired gate matters because probes happen at
            # round_idx 3, 7, 11, …; without it, a DOM-only site would
            # be killed at round 3 BEFORE the first probe ran.
            last_captured_count = len(captured_items)
            no_growth_rounds = 0
            for round_idx in range(max_rounds):
                _check_cancelled(cancel_event, f"network_dom_round_{round_idx}_start")
                if len(captured_items) >= max_comments:
                    break
                if time.time() - start > PLAYWRIGHT_TIMEOUT:
                    break

                _scroll_page_for_comments(page, round_idx)
                _check_cancelled(cancel_event, f"network_dom_round_{round_idx}_after_scroll")
                page.wait_for_timeout(900 if captured_items else 1300)
                _check_cancelled(cancel_event, f"network_dom_round_{round_idx}_after_wait")

                if round_idx % 4 == 3 or len(captured_items) >= _success_threshold(max_comments):
                    dom_probe_count += 1
                    _check_cancelled(cancel_event, f"network_dom_probe_{dom_probe_count}_before_content")
                    html = page.content()
                    _check_cancelled(cancel_event, f"network_dom_probe_{dom_probe_count}_before_parse")
                    dom_items = _normal_dicts_to_items(
                        scrape_normal(html, page_url, max_comments),
                        default_source="playwright_dom_probe",
                    )
                    _check_cancelled(cancel_event, f"network_dom_probe_{dom_probe_count}_after_parse")
                    if dom_items:
                        captured_items = dedupe_comments(captured_items + dom_items)[:max_comments]

                cur_count = len(captured_items)
                if cur_count > last_captured_count:
                    no_growth_rounds = 0
                    last_captured_count = cur_count
                else:
                    no_growth_rounds += 1
                    if no_growth_rounds >= 4 and dom_probe_count >= 1:
                        logger.info(
                            "[ADAPTIVE SCRAPER][network_dom_early_stop] %s",
                            {
                                "rounds_done": round_idx + 1,
                                "rounds_budget": max_rounds,
                                "captured": cur_count,
                                "dom_probes": dom_probe_count,
                            },
                        )
                        break

            _check_cancelled(cancel_event, "network_dom_before_followup")
            if len(captured_items) < max_comments:
                followup_items = _fetch_followup_comment_pages(
                    comment_response_urls,
                    existing_count=len(captured_items),
                    max_comments=max_comments,
                    platform=platform,
                    referer=page_url,
                    cancel_event=cancel_event,
                )
                _check_cancelled(cancel_event, "network_dom_after_followup")
                if followup_items:
                    captured_items = dedupe_comments(captured_items + followup_items)[:max_comments]

            _check_cancelled(cancel_event, "network_dom_before_final_dom")
            if len(captured_items) < max_comments:
                dom_probe_count += 1
                html = page.content()
                _check_cancelled(cancel_event, "network_dom_final_before_parse")
                dom_items = _normal_dicts_to_items(
                    scrape_normal(html, page_url, max_comments),
                    default_source="playwright_dom_final",
                )
                _check_cancelled(cancel_event, "network_dom_final_after_parse")
                captured_items = dedupe_comments(captured_items + dom_items)[:max_comments]

            browser.close()
    except AnalysisCancelledError:
        raise
    except Exception as exc:
        logger.info("[ADAPTIVE SCRAPER][error] %s", {"url": page_url, "error": str(exc), "type": type(exc).__name__})
        return AdaptiveScrapeResult(
            items=apply_rank(dedupe_comments(captured_items)[:max_comments]),
            strategy="network_json" if captured_items else "none",
            blocked_reason=blocked_reason or type(exc).__name__,
            signals={"response_count": response_count, "comment_response_count": comment_response_count},
        )

    items = apply_rank(dedupe_comments(captured_items)[:max_comments])
    strategy = "network_json" if comment_response_count else "dom_probe"
    return AdaptiveScrapeResult(
        items=items,
        strategy=strategy if items else "none",
        blocked_reason=blocked_reason,
        signals={
            "response_count": response_count,
            "comment_response_count": comment_response_count,
            "comment_response_urls": len(set(comment_response_urls)),
            "dom_probe_count": dom_probe_count,
        },
    )


def _fetch_followup_comment_pages(
    response_urls: list[str],
    *,
    existing_count: int,
    max_comments: int,
    platform: str,
    referer: str,
    cancel_event=None,
) -> list[CommentItem]:
    _check_cancelled(cancel_event, "followup_pages_start")
    collected: list[CommentItem] = []
    remaining = max(0, max_comments - existing_count)
    return_limit = remaining + 25
    if remaining <= 0:
        return []

    # Today only Bilibili has a follow-up page fetcher. Other platforms get
    # an early return so we don't waste request cycles probing URLs that no
    # specialized fetcher knows how to read.
    if platform != "Bilibili":
        return []

    from .platforms.bilibili import fetch_bilibili_reply_pages

    for response_url in dict.fromkeys(response_urls):
        _check_cancelled(cancel_event, "followup_page_before_fetch")
        request_limit = remaining - len(collected) + 50
        items = fetch_bilibili_reply_pages(
            response_url,
            max_comments=request_limit,
            platform=platform,
            referer=referer,
            cancel_event=cancel_event,
            extract_comment_items_from_json=extract_comment_items_from_json,
            check_cancelled=_check_cancelled,
        )
        _check_cancelled(cancel_event, "followup_page_after_fetch")
        if items:
            collected = dedupe_comments(collected + items)
        if len(collected) >= return_limit:
            break

    return collected[:return_limit]


def extract_comment_items_from_json(
    payload: Any,
    max_comments: int,
    platform: str = "Generic",
    source_url: str | None = None,
) -> list[CommentItem]:
    comments: list[CommentItem] = []
    _walk_json_for_comments(payload, comments, max_comments=max_comments, platform=platform, source_url=source_url)
    return apply_rank(dedupe_comments(comments)[:max_comments])


def _walk_json_for_comments(
    node: Any,
    comments: list[CommentItem],
    *,
    max_comments: int,
    platform: str,
    source_url: str | None,
    parent_comment_id: str | None = None,
    depth: int = 0,
) -> None:
    if len(comments) >= max_comments or depth > 20:
        return

    if isinstance(node, list):
        for item in node:
            _walk_json_for_comments(
                item,
                comments,
                max_comments=max_comments,
                platform=platform,
                source_url=source_url,
                parent_comment_id=parent_comment_id,
                depth=depth + 1,
            )
            if len(comments) >= max_comments:
                break
        return

    if not isinstance(node, dict):
        return

    item = _comment_item_from_json_object(node, platform=platform, source_url=source_url, parent_comment_id=parent_comment_id)
    next_parent = parent_comment_id
    if item:
        comments.append(item)
        next_parent = item.source_comment_id or parent_comment_id
        if len(comments) >= max_comments:
            return

    for key, value in node.items():
        if key in {"member", "user", "author", "owner", "content"}:
            continue
        if isinstance(value, (dict, list)):
            _walk_json_for_comments(
                value,
                comments,
                max_comments=max_comments,
                platform=platform,
                source_url=source_url,
                parent_comment_id=next_parent if key in {"replies", "children", "comments"} else parent_comment_id,
                depth=depth + 1,
            )
            if len(comments) >= max_comments:
                break


def _comment_item_from_json_object(
    obj: dict[str, Any],
    *,
    platform: str,
    source_url: str | None,
    parent_comment_id: str | None,
) -> CommentItem | None:
    text = _extract_text(obj)
    if not text or not looks_like_comment(text):
        return None

    source_comment_id = _first_scalar(obj, ID_KEYS)
    likes = _first_number(obj, LIKE_KEYS)
    timestamp = _first_scalar(obj, TIME_KEYS)
    author = _extract_author(obj)
    reply_depth = 1 if parent_comment_id else 0

    return CommentItem(
        text=text,
        source_comment_id=source_comment_id,
        parent_comment_id=parent_comment_id,
        timestamp=normalize_timestamp(timestamp) if timestamp not in (None, "") else None,
        likes=likes,
        score=likes,
        is_reply=bool(parent_comment_id),
        reply_depth=reply_depth,
        user={"display_name": author, "account_age_days": None, "country": None},
        metadata={
            "platform": platform,
            "source": "adaptive_network_json",
            "source_url": source_url,
        },
    )


def _extract_text(obj: dict[str, Any]) -> str:
    for key in TEXT_KEYS:
        value = obj.get(key)
        if isinstance(value, str):
            return clean_text(value)

    content = obj.get("content")
    if isinstance(content, dict):
        for key in TEXT_KEYS:
            value = content.get(key)
            if isinstance(value, str):
                return clean_text(value)
    return ""


def _extract_author(obj: dict[str, Any]) -> str | None:
    for key in ("member", "user", "author", "owner"):
        value = obj.get(key)
        if isinstance(value, dict):
            author = _first_scalar(value, ("uname", "name", "nickname", "display_name", "username"))
            if author:
                return author

    return _first_scalar(obj, ("uname", "name", "nickname", "author", "username", "display_name"))


def _first_scalar(obj: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = obj.get(key)
        if isinstance(value, (str, int, float)) and str(value).strip():
            return str(value)
    return None


def _first_number(obj: dict[str, Any], keys: tuple[str, ...]) -> int:
    for key in keys:
        value = obj.get(key)
        parsed = parse_compact_number(value)
        if parsed is not None:
            return parsed
    return 0


def _normal_dicts_to_items(comments: list[dict], default_source: str) -> list[CommentItem]:
    items: list[CommentItem] = []
    for comment in comments or []:
        text = clean_text(comment.get("text"))
        if not text or not looks_like_comment(text):
            continue
        metadata = dict(comment.get("metadata") or {})
        metadata.setdefault("source", default_source)
        items.append(
            CommentItem(
                text=text,
                likes=int(comment.get("likes") or 0),
                timestamp=comment.get("timestamp"),
                is_reply=bool(comment.get("is_reply")),
                reply_depth=int(comment.get("reply_depth") or 0),
                parent_comment_id=comment.get("parent_comment_id"),
                source_comment_id=comment.get("source_comment_id"),
                user={"display_name": comment.get("author"), "account_age_days": None, "country": None},
                metadata=metadata,
            )
        )
    return dedupe_comments(items)


def _looks_like_comment_response_url(url: str) -> bool:
    return any(marker in url for marker in COMMENT_RESPONSE_MARKERS)


def _resolve_scroll_rounds(max_comments: int) -> int:
    return min(80, max(18, (max_comments // 20) * 6))


def _scroll_page_for_comments(page, round_idx: int) -> None:
    try:
        if round_idx % 3 == 2:
            page.evaluate("() => window.scrollTo(0, document.documentElement.scrollHeight)")
        page.mouse.wheel(0, 4200)
    except Exception:
        page.mouse.wheel(0, 4200)


def _detect_blocked_page(page) -> str | None:
    try:
        title = clean_text(page.title()).lower()
        body = clean_text(page.locator("body").inner_text(timeout=1500)).lower()
    except Exception:
        return None

    text = f"{title} {body[:1000]}"
    if "captcha" in text or "robot check" in text:
        return "captcha_or_robot_check"
    if "sign in" in text and ("amazon" in text or "login" in text):
        return "sign_in_required"
    if "verify you are human" in text:
        return "human_verification_required"
    return None
