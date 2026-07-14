"""Playwright-driven deep-mode scraper for review and comment pages.

Used by the deep pipeline when network-JSON fetchers and the Apify
specialized route are not enough — most commonly for sites whose
reviews are mounted by JavaScript only after first paint. Handles two
flavours of page:

* **Bazaarvoice-like** widgets (``BV_LIKE_PLATFORMS``: BestBuy, Agoda
  reviews, ...): registers an HTTP response capture so the parsed BV
  payload can be merged with what scrolling + clicks reveal in the DOM.
* **Generic** sites: scrolls, expands review panels, and reads visible
  elements matching ``COMMENT_SELECTORS``.

Raises :class:`BlockedPageError` when an anti-bot page is detected
(e.g. ``/px/`` interstitials on Amazon) and :class:`PageLoadError`
when navigation itself fails — the caller then falls back to other
strategies in the deep pipeline.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from playwright.async_api import Browser, BrowserContext, Error as PlaywrightError, Locator, Page, Response, TimeoutError as PlaywrightTimeoutError, async_playwright

from ...config.playwright_models import ScrapeConfig, ScrapeResult
from ...utils.scraper_utils import clean_text, normalize_timestamp
from .bazaarvoice import (
    normalize_bazaarvoice_payload_reviews,
    register_bazaarvoice_response_capture,
)
from .exceptions import BlockedPageError, PageLoadError


# Platforms whose review widgets are served by Bazaarvoice (or close
# variants). Only these run the BV-flavored part of the pipeline:
# response listener, panel-opener clicks, and `_normalize_bazaarvoice_payload_reviews`
# merge. Truly generic sites skip all of that.
BV_LIKE_PLATFORMS: frozenset[str] = frozenset({
    "BestBuy",
    "AgodaReviews",
})

logger = logging.getLogger(__name__)

EMPTY_HTML_MAX_BYTES = 128
EMPTY_BODY_TEXT_MAX_BYTES = 8


COMMENT_SELECTORS = [
    "section[class*='bv-review-']",
    "[itemprop='review']",
    "[data-bv-review-id]",
    "[data-review-id]",
]

REVIEW_READY_SELECTORS = [
    "section[class*='bv-review-']",
    "section[id^='bv-review-']",
    "[itemprop='review']",
    "[itemprop='reviewBody']",
    "[data-bv-review-id]",
    "[data-review-id]",
    "[class*='bv-review' i][class*='text' i]",
]

REVIEW_CONTAINER_SELECTORS = [
    "[class*='reviews_container' i]",
    "[class*='bv_review_maincontainer' i]",
    "[class*='bv-content-review' i]",
    "[class*='bv-rnr__ioct8z' i]",
    "[data-bv-show='reviews']",
]

REVIEW_ENTRY_SELECTORS = [
    "#pdp-ratings-reviews button:has-text('Read Reviews')",
    "#pdp-ratings-reviews button:has-text('See all reviews')",
    "#pdp-ratings-reviews button:has-text('All Reviews')",
    "#pdp-ratings-reviews button:has-text('Reviews')",
    "#pdp-ratings-reviews a:has-text('Read Reviews')",
    "#pdp-ratings-reviews a:has-text('See all reviews')",
    "#pdp-ratings-reviews a:has-text('All Reviews')",
    "#pdp-ratings-reviews a:has-text('Reviews')",
    "#pdp-ratings-reviews .bv_button_buttonFull",
    "#pdp-ratings-reviews .bv_main_rating_button",
    "#pdp-ratings-reviews .bv_numreviews_component_container",
    "#pdp-ratings-reviews .bv_numreviews_text",
    "#pdp-ratings-reviews .bv_numReviews_component_container",
    "#pdp-ratings-reviews .bv_numReviews_text",
    "#pdp-ratings-reviews [itemprop='reviewCount']",
    "#pdp-ratings-reviews [class*='numreviews' i]",
    "#pdp-ratings-reviews button",
    "#pdp-ratings-reviews a",
    ".bv_button_buttonFull",
    ".bv_main_rating_button",
    "[data-bv-show='rating_summary'] button",
]

AUTHOR_SELECTORS = [
    "[itemprop='author']",
    "[class*='author' i]",
    "[class*='user' i]",
    "[data-testid*='author' i]",
]

TIME_SELECTORS = [
    "time",
    "[itemprop='datePublished']",
    "[itemprop='dateCreated']",
    "[class*='time' i]",
    "[class*='date' i]",
]

TITLE_SELECTORS = [
    "[itemprop='headline']",
    "[class*='review-title' i]",
    "[data-testid*='title' i]",
]

LIKE_SELECTORS = [
    "[class*='like' i]",
    "[class*='helpful' i]",
    "[class*='vote' i]",
]

AGGREGATE_PATTERNS = [
    r"read\s+\d+\s+reviews?",
    r"write\s+a\s+review",
    r"same\s+page\s+link",
    r"^\d\.\d\s*\(\d+\)$",
    r"^\d\.\d\(\d+\)$",
]

RATING_PREFIX_RE = re.compile(r"^\s*\d+(?:\.\d+)?\s+out of 5 stars\.\s*", re.I)

TIMESTAMP_RE = re.compile(
    r"\b("
    r"\d+\s+(?:minute|minutes|hour|hours|day|days|week|weeks|month|months|year|years)\s+ago|"
    r"a\s+(?:minute|hour|day|week|month|year)\s+ago|"
    r"today|yesterday|"
    r"\d+\s*(?:分钟前|小时前|天前|周前|星期前|个月前|月前|年前)|"
    r"(?:一|二|两|三|四|五|六|七|八|九|十)\s*(?:分钟|小时|天|周|星期|个月|月|年)前|"
    r"昨天|今天|刚刚|一周前|一周之前|一個星期前|一個月前"
    r")\b",
    re.I,
)

RECOMMENDATION_RE = re.compile(
    r"\b(?:Yes,\s*I recommend this product\.?|No,\s*I do not recommend this product\.?)\b",
    re.I,
)

ORIGINALLY_POSTED_RE = re.compile(r"\bOriginally posted on .*?$", re.I)
PROMOTION_PREFIX_RE = re.compile(r"^\s*\[This review was collected as part of a promotion\.\]\s*", re.I)

BLOCKED_MARKERS = [
    "robot or human?",
    "confirm that you’re human",
    "confirm that you're human",
    "activate and hold the button",
    "px-captcha",
    "/px/",
    "human verification challenge",
    "access denied",
]

SOFT_CAPTCHA_MARKERS = [
    "captcha",
    "recaptcha",
    "hcaptcha",
    "grecaptcha",
]

SOFT_CAPTCHA_CONFIRMATION_MARKERS = [
    "please verify you are human",
    "verify you are human",
    "confirm that you're human",
    "confirm that you are human",
    "security check",
    "complete the captcha",
    "human verification",
    "access denied",
    "why have i been blocked",
]

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/135.0.0.0 Safari/537.36"
)


def _core_debug(event: str, **fields: Any) -> None:
    logger.info("[PW CORE DEBUG][%s] %s", event, fields)


def _looks_like_review_trigger_label(label: str | None) -> bool:
    if not label:
        return False
    lowered = label.lower()
    trigger_tokens = (
        "read reviews",
        "see all reviews",
        "all reviews",
        "reviews",
        "review",
        "rating",
    )
    if "news & reviews" in lowered:
        return False
    return any(token in lowered for token in trigger_tokens)


def parse_int_from_text(value: str | None) -> int:
    if not value:
        return 0
    match = re.search(r"(\d[\d,]*)", value)
    if not match:
        return 0
    return int(match.group(1).replace(",", ""))


def looks_like_aggregate_block(text: str) -> bool:
    lowered = text.lower().strip()
    return any(re.search(pattern, lowered) for pattern in AGGREGATE_PATTERNS)


def strip_review_footer(text: str) -> str:
    stripped = RECOMMENDATION_RE.sub("", text)
    stripped = ORIGINALLY_POSTED_RE.sub("", stripped)
    return clean_text(stripped)


def parse_review_fields(
    raw_text: str,
    author_hint: str | None,
    title_hint: str | None,
    timestamp_hint: str | None,
) -> tuple[str | None, str | None, str]:
    text = clean_text(raw_text)
    if not text:
        return title_hint, timestamp_hint, text

    working = RATING_PREFIX_RE.sub("", text)
    timestamp = timestamp_hint
    time_match = TIMESTAMP_RE.search(working)
    if not timestamp and time_match:
        timestamp = clean_text(time_match.group(1))

    title = title_hint
    body = working

    if time_match:
        prefix = clean_text(working[: time_match.start()])
        suffix = clean_text(working[time_match.end() :])

        if not title and author_hint:
            escaped_author = re.escape(author_hint.strip())
            match = re.match(rf"^(.*?)(?:[\s\-–—|,:]+)?{escaped_author}$", prefix, flags=re.I)
            if match:
                guessed_title = clean_text(match.group(1))
                if guessed_title and guessed_title.lower() != author_hint.lower():
                    title = guessed_title

        if not title and prefix and len(prefix.split()) >= 4:
            title = prefix

        body = suffix

    body = PROMOTION_PREFIX_RE.sub("", body)
    body = strip_review_footer(body)
    body = clean_text(body)

    normalized_timestamp = normalize_timestamp(timestamp) if timestamp else None
    return title, normalized_timestamp, body


async def text_from_first(page_or_locator: Page | Locator, selectors: list[str]) -> str | None:
    for selector in selectors:
        locator = page_or_locator.locator(selector).first
        try:
            count = await locator.count()
            if count == 0:
                continue
            text = clean_text(await locator.inner_text())
            if text:
                return text
        except Exception:
            continue
    return None


async def get_visible_review_count(page: Page) -> int:
    for selector in REVIEW_READY_SELECTORS:
        try:
            count = await page.locator(selector).count()
            if count > 0:
                return count
        except Exception:
            continue
    return 0


async def _locator_label(locator: Locator) -> str:
    label_parts: list[str] = []
    try:
        text = clean_text(await locator.inner_text())
        if text:
            label_parts.append(text)
    except Exception:
        pass

    for attr in ("aria-label", "title", "data-testid"):
        try:
            value = clean_text(await locator.get_attribute(attr))
            if value:
                label_parts.append(value)
        except Exception:
            continue

    return " | ".join(dict.fromkeys(label_parts))


async def _review_surface_state(page: Page) -> dict[str, Any]:
    review_card_count = await get_visible_review_count(page)
    review_container_detected = False
    review_container_selector = None

    for selector in REVIEW_CONTAINER_SELECTORS:
        try:
            count = await page.locator(selector).count()
            if count > 0:
                review_container_detected = True
                review_container_selector = selector
                break
        except Exception:
            continue

    expanded_buttons = 0
    for selector in ("#pdp-ratings-reviews button[aria-expanded='true']", "[data-bv-show='rating_summary'] button[aria-expanded='true']"):
        try:
            expanded_buttons += await page.locator(selector).count()
        except Exception:
            continue

    return {
        "review_card_count": review_card_count,
        "review_container_detected": review_container_detected,
        "review_container_selector": review_container_selector,
        "expanded_buttons": expanded_buttons,
    }


async def _save_debug_snapshot(
    page: Page,
    stage: str,
    config: ScrapeConfig,
    snapshots: dict[str, str],
) -> None:
    if not config.save_debug_html:
        return
    try:
        snapshots[stage] = await page.content()
        _core_debug("saved_debug_snapshot", stage=stage, bytes=len(snapshots[stage]))
    except Exception as exc:
        _core_debug("save_debug_snapshot_fail", stage=stage, error=str(exc))


async def _save_debug_screenshot(
    page: Page,
    stage: str,
    config: ScrapeConfig,
    screenshots: dict[str, bytes],
) -> None:
    if not config.save_debug_html:
        return
    try:
        screenshots[stage] = await page.screenshot(full_page=True, type="png")
        _core_debug("saved_debug_screenshot", stage=stage, bytes=len(screenshots[stage]))
    except Exception as exc:
        _core_debug("save_debug_screenshot_fail", stage=stage, error=str(exc))


async def _collect_page_diagnostics(
    page: Page,
    goto_response: Response | None = None,
) -> dict[str, Any]:
    diagnostics: dict[str, Any] = {
        "page_url": page.url,
        "response_url": goto_response.url if goto_response else None,
        "response_status": goto_response.status if goto_response else None,
        "response_ok": goto_response.ok if goto_response else None,
    }

    try:
        diagnostics["title"] = clean_text(await page.title())
    except Exception:
        diagnostics["title"] = ""

    try:
        diagnostics["html_bytes"] = len(await page.content())
    except Exception:
        diagnostics["html_bytes"] = -1

    try:
        body_text = clean_text(await page.locator("body").inner_text())
    except Exception:
        body_text = ""
    diagnostics["body_text_bytes"] = len(body_text)
    diagnostics["body_text_preview"] = body_text[:200]

    try:
        diagnostics["ready_state"] = await page.evaluate("() => document.readyState")
    except Exception:
        diagnostics["ready_state"] = None

    try:
        diagnostics["body_child_element_count"] = await page.evaluate(
            "() => document.body ? document.body.childElementCount : 0"
        )
    except Exception:
        diagnostics["body_child_element_count"] = None

    try:
        diagnostics["document_element_bytes"] = await page.evaluate(
            "() => document.documentElement ? document.documentElement.outerHTML.length : 0"
        )
    except Exception:
        diagnostics["document_element_bytes"] = None

    return diagnostics


def _looks_like_empty_page(diagnostics: dict[str, Any]) -> bool:
    html_bytes = diagnostics.get("html_bytes")
    body_text_bytes = diagnostics.get("body_text_bytes")
    body_child_element_count = diagnostics.get("body_child_element_count")
    document_element_bytes = diagnostics.get("document_element_bytes")
    title = diagnostics.get("title") or ""

    html_small = isinstance(html_bytes, int) and 0 <= html_bytes <= EMPTY_HTML_MAX_BYTES
    body_empty = isinstance(body_text_bytes, int) and 0 <= body_text_bytes <= EMPTY_BODY_TEXT_MAX_BYTES
    body_has_no_children = body_child_element_count in (0, None)
    document_small = document_element_bytes in (0, 39, None)
    title_empty = not str(title).strip()

    return html_small and body_empty and body_has_no_children and document_small and title_empty


def _extract_protocol_error_reason(error_text: str) -> str:
    protocol_markers = (
        "ERR_HTTP2_PROTOCOL_ERROR",
        "ERR_HTTP_PROTOCOL_ERROR",
        "ERR_CONNECTION_CLOSED",
        "ERR_CONNECTION_RESET",
        "ERR_NETWORK_CHANGED",
        "ERR_FAILED",
    )
    for marker in protocol_markers:
        if marker in error_text:
            return marker
    return "goto_transport_error"


def _is_retryable_goto_reason(reason: str) -> bool:
    return reason in {
        "ERR_HTTP2_PROTOCOL_ERROR",
        "ERR_HTTP_PROTOCOL_ERROR",
        "ERR_CONNECTION_CLOSED",
        "ERR_CONNECTION_RESET",
        "ERR_NETWORK_CHANGED",
        "ERR_FAILED",
    }


async def _raise_goto_failure(
    page: Page,
    url: str,
    stage: str,
    error_text: str,
) -> None:
    try:
        html = await page.content()
    except Exception:
        html = None

    try:
        screenshot_bytes = await page.screenshot(full_page=True, type="png")
    except Exception:
        screenshot_bytes = None

    diagnostics = await _collect_page_diagnostics(page)
    diagnostics["goto_error"] = error_text
    _core_debug("goto_failure", stage=stage, diagnostics=diagnostics)

    raise PageLoadError(
        url=url,
        stage=stage,
        reason=_extract_protocol_error_reason(error_text),
        html=html,
        screenshot_bytes=screenshot_bytes,
        diagnostics=diagnostics,
    )


async def _record_stage_debug_artifacts(
    page: Page,
    stage: str,
    config: ScrapeConfig,
    snapshots: dict[str, str],
    screenshots: dict[str, bytes],
    diagnostics_by_stage: dict[str, dict[str, Any]],
    goto_response: Response | None = None,
    navigation_profile_label: str | None = None,
) -> dict[str, Any]:
    await _save_debug_snapshot(page, stage, config, snapshots)
    await _save_debug_screenshot(page, stage, config, screenshots)
    diagnostics = await _collect_page_diagnostics(page, goto_response=goto_response)
    if navigation_profile_label:
        diagnostics["navigation_profile"] = navigation_profile_label
    diagnostics_by_stage[stage] = diagnostics
    _core_debug("page_diagnostics", stage=stage, diagnostics=diagnostics)
    return diagnostics


async def _drain_response_tasks(response_tasks: list[asyncio.Task[Any]]) -> None:
    if not response_tasks:
        return
    await asyncio.gather(*list(response_tasks), return_exceptions=True)


def _dedupe_review_dicts(reviews: list[dict[str, Any]], max_comments: int) -> list[dict[str, Any]]:
    deduped: list[dict[str, Any]] = []
    seen: set[str] = set()

    for review in reviews:
        text_key = clean_text(review.get("text") or "").lower()
        author_key = clean_text(review.get("author") or "").lower()
        timestamp_key = clean_text(review.get("timestamp") or "").lower()
        if not text_key:
            continue
        key = f"{text_key[:500]}|{author_key}|{timestamp_key}"
        if key in seen:
            continue
        seen.add(key)
        deduped.append(review)
        if len(deduped) >= max_comments:
            break

    return deduped


async def _try_open_review_panel_via_js(page: Page) -> bool:
    try:
        clicked = await page.evaluate(
            """
            () => {
                const root =
                    document.querySelector('#pdp-ratings-reviews') ||
                    document.querySelector('[data-testid="pdp-ratings-reviews"]') ||
                    document.querySelector('[data-bv-show="rating_summary"]');
                if (!root) return false;

                const isTrigger = (el) => {
                    const text = (el.innerText || el.textContent || '').toLowerCase().trim();
                    const offscreen = Array.from(el.querySelectorAll('.bv_offscreen_text'))
                        .map(node => (node.textContent || '').toLowerCase().trim())
                        .join(' ');
                    const aria = (el.getAttribute('aria-label') || '').toLowerCase();
                    const cls = (el.className || '').toString().toLowerCase();
                    const joined = `${text} ${offscreen} ${aria} ${cls}`;
                    if (joined.includes('news & reviews')) return false;
                    return [
                        'read reviews',
                        'see all reviews',
                        'all reviews',
                        'reviews',
                        'review',
                        'rating'
                    ].some(token => joined.includes(token));
                };

                const candidates = Array.from(root.querySelectorAll('button, a, [role="button"], .bv_numreviews_component_container, .bv_numreviews_text, .bv_numReviews_component_container, .bv_numReviews_text, [itemprop="reviewCount"]'));
                for (const el of candidates) {
                    if (!isTrigger(el)) continue;
                    el.scrollIntoView({ behavior: 'instant', block: 'center' });
                    el.click();
                    return true;
                }

                return false;
            }
            """
        )
        return bool(clicked)
    except Exception:
        return False


async def detect_blocked_page(page: Page) -> tuple[bool, str, str, str]:
    try:
        title = clean_text(await page.title())
    except Exception:
        title = ""

    try:
        html = await page.content()
    except Exception:
        html = ""

    try:
        body_text = clean_text(await page.locator("body").inner_text())
    except Exception:
        body_text = ""

    lowered_title = title.lower()
    lowered_html = html.lower()
    lowered_body = body_text.lower()

    for marker in BLOCKED_MARKERS:
        if marker in lowered_title or marker in lowered_html or marker in lowered_body:
            _core_debug("blocked_page_detected", marker=marker, title=title)
            return True, marker, title, html

    soft_marker_present = any(
        marker in lowered_title or marker in lowered_html or marker in lowered_body
        for marker in SOFT_CAPTCHA_MARKERS
    )
    soft_confirmation_present = any(
        marker in lowered_title or marker in lowered_body
        for marker in SOFT_CAPTCHA_CONFIRMATION_MARKERS
    )
    if soft_marker_present and soft_confirmation_present:
        _core_debug("blocked_page_detected", marker="soft_captcha_confirmation", title=title)
        return True, "soft_captcha_confirmation", title, html

    return False, "", title, html


async def ensure_not_blocked_page(page: Page, url: str, stage: str) -> None:
    blocked, marker, _title, html = await detect_blocked_page(page)
    if blocked:
        raise BlockedPageError(url=url, stage=stage, reason=marker, html=html)


async def ensure_page_not_empty(
    page: Page,
    url: str,
    stage: str,
    diagnostics: dict[str, Any] | None = None,
) -> None:
    page_diagnostics = diagnostics or await _collect_page_diagnostics(page)
    if not _looks_like_empty_page(page_diagnostics):
        return

    try:
        html = await page.content()
    except Exception:
        html = None

    try:
        screenshot_bytes = await page.screenshot(full_page=True, type="png")
    except Exception:
        screenshot_bytes = None

    _core_debug("empty_page_detected", stage=stage, diagnostics=page_diagnostics)
    raise PageLoadError(
        url=url,
        stage=stage,
        reason="empty_page_or_blocked_shell",
        html=html,
        screenshot_bytes=screenshot_bytes,
        diagnostics=page_diagnostics,
    )


async def scroll_for_comments(page: Page, rounds: int, pause_ms: int, distance: int = 3000, cancel_event=None) -> None:
    """Scroll the page to coax lazy-loaded content into the DOM, with an
    early-stop when the page stops growing.

    Earlier this loop just ran the full `rounds` budget unconditionally,
    which on pages whose content fits in a single screen (e.g. a
    productreview.com.au category page that paints all visible review
    cards on first render) burned ~50s of pure no-op scrolls. The
    generic-expansion phase that runs after this already has a
    no-progress detector; mirroring it here means we bail out of the
    fixed budget the moment the page actually settles, regardless of
    whether further click-to-load buttons exist.

    A three-round grace window absorbs single-round measurement jitter
    (lazy-loaded images causing a brief layout reflow without new
    review cards, etc.) before we conclude the page is done growing.
    """

    async def _measure_height() -> int:
        try:
            value = await page.evaluate(
                "() => document.documentElement && document.documentElement.scrollHeight"
            )
            return int(value) if value else 0
        except Exception:
            return 0

    last_height = await _measure_height()
    no_progress = 0

    for index in range(rounds):
        if cancel_event and cancel_event.is_set():
            break
        await page.mouse.wheel(0, distance)
        await page.wait_for_timeout(pause_ms)
        _core_debug("scroll_round", round=index + 1, pause_ms=pause_ms, distance=distance)

        cur_height = await _measure_height()
        if cur_height <= last_height:
            no_progress += 1
            if no_progress >= 3:
                _core_debug(
                    "scroll_early_stop",
                    rounds_done=index + 1,
                    rounds_budget=rounds,
                    height=cur_height,
                )
                break
        else:
            no_progress = 0
        last_height = cur_height


async def jump_to_reviews(page: Page) -> None:
    try:
        await page.evaluate(
            """
            () => {
                const el =
                    document.querySelector('#pdp-ratings-reviews') ||
                    document.querySelector('[data-testid="pdp-ratings-reviews"]') ||
                    document.querySelector('[data-bv-show="rating_summary"]');
                if (el) el.scrollIntoView({ behavior: 'instant', block: 'center' });
            }
            """
        )
        await page.wait_for_timeout(1200)
        _core_debug("jump_to_reviews_ok", surface=await _review_surface_state(page))
    except Exception as exc:
        _core_debug("jump_to_reviews_fail", error=str(exc))


async def click_one(locator: Locator) -> bool:
    try:
        await locator.scroll_into_view_if_needed()
    except Exception:
        pass

    try:
        await locator.hover(timeout=3000)
    except Exception:
        pass

    try:
        await locator.click(timeout=5000)
        return True
    except Exception:
        pass

    try:
        await locator.click(timeout=5000, force=True)
        return True
    except Exception:
        pass

    try:
        await locator.evaluate("(el) => el.click()")
        return True
    except Exception:
        return False


async def click_reviews_entry(page: Page) -> bool:
    clicked_any = False

    for selector in REVIEW_ENTRY_SELECTORS:
        try:
            locator = page.locator(selector)
            count = await locator.count()
            _core_debug("click_reviews_entry_probe", selector=selector, count=count)
            if count == 0:
                continue

            limit = min(count, 5)
            for index in range(limit):
                candidate = locator.nth(index)
                label = await _locator_label(candidate)
                if selector.endswith("button") or selector.endswith("a") or selector in {
                    "#pdp-ratings-reviews button",
                    "#pdp-ratings-reviews a",
                    "[data-bv-show='rating_summary'] button",
                    "[data-bv-show='rating_summary'] a",
                }:
                    if not _looks_like_review_trigger_label(label):
                        continue

                ok = await click_one(candidate)
                if not ok:
                    _core_debug(
                        "click_reviews_entry_fail",
                        selector=selector,
                        index=index,
                        label=label,
                        error="all click strategies failed",
                    )
                    continue

                clicked_any = True
                await page.wait_for_timeout(2500)
                state = await _review_surface_state(page)
                _core_debug(
                    "click_reviews_entry_ok",
                    selector=selector,
                    index=index,
                    label=label,
                    surface=state,
                )
                if state["review_card_count"] > 0 or state["review_container_detected"] or state["expanded_buttons"] > 0:
                    return True
        except Exception as exc:
            _core_debug("click_reviews_entry_fail", selector=selector, error=str(exc))

    if await _try_open_review_panel_via_js(page):
        clicked_any = True
        await page.wait_for_timeout(2500)
        _core_debug("click_reviews_entry_ok", selector="js_fallback", surface=await _review_surface_state(page))

    if not clicked_any:
        _core_debug("click_reviews_entry_fail", selector="all", error="no matching review triggers found")
    return clicked_any


async def wait_for_review_cards(page: Page) -> bool:
    for selector in REVIEW_READY_SELECTORS:
        try:
            await page.wait_for_selector(selector, timeout=5000)
            _core_debug("wait_for_review_cards_ok", selector=selector, surface=await _review_surface_state(page))
            return True
        except PlaywrightTimeoutError:
            continue
        except Exception as exc:
            _core_debug("wait_for_review_cards_error", selector=selector, error=str(exc))

    for attempt in range(3):
        try:
            await page.evaluate(
                """
                () => {
                    const root =
                        document.querySelector('#pdp-ratings-reviews') ||
                        document.querySelector('[data-testid="pdp-ratings-reviews"]');
                    if (root) root.scrollIntoView({ behavior: 'instant', block: 'center' });
                }
                """
            )
        except Exception:
            pass

        await page.mouse.wheel(0, 2500)
        await page.wait_for_timeout(2500)
        state = await _review_surface_state(page)
        if state["review_card_count"] > 0:
            _core_debug("wait_for_review_cards_ok", selector="state_probe", attempt=attempt + 1, surface=state)
            return True
        if state["review_container_detected"]:
            _core_debug("wait_for_review_cards_pending_container", attempt=attempt + 1, surface=state)

    _core_debug("wait_for_review_cards_timeout", surface=await _review_surface_state(page))
    return False


async def load_more_reviews(page: Page, target_count: int, max_rounds: int = 20, cancel_event=None) -> None:
    load_more_selectors = [
        "button:has-text('Load more reviews')",
        "button:has-text('Load more')",
        "button:has-text('Show more')",
        "button:has-text('Next')",
        "a:has-text('Next')",
        "button[aria-label*='next' i]",
        "a[aria-label*='next' i]",
        "[class*='bv-content-pagination' i] button",
        "[class*='bv-content-pagination' i] a",
        "[class*='load-more' i]",
        "[class*='show-more' i]",
        "[class*='next-page' i]",
        "[class*='pagination'] a:last-child",
        "[class*='pagination'] button:last-child",
    ]

    dynamic_max_rounds = max(max_rounds, min(60, max(20, (target_count // 20) * 4)))
    max_zero_progress_rounds = 4 if target_count < 150 else 6
    zero_progress_rounds = 0
    last_count = await get_visible_review_count(page)
    _core_debug(
        "load_more_init",
        initial_count=last_count,
        target_count=target_count,
        max_rounds=dynamic_max_rounds,
        max_zero_progress_rounds=max_zero_progress_rounds,
    )

    for step in range(dynamic_max_rounds):
        if cancel_event and cancel_event.is_set():
            break
        if last_count >= target_count:
            _core_debug("load_more_stop", reason="target_reached", final_count=last_count)
            break

        probe_wait_ms = 1600 if zero_progress_rounds >= 2 else 900
        await page.mouse.wheel(0, 5000)
        await page.wait_for_timeout(probe_wait_ms)

        current_count = await get_visible_review_count(page)
        _core_debug("load_more_probe", round=step + 1, current_count=current_count, last_count=last_count)

        clicked = False
        for selector in load_more_selectors:
            try:
                button = page.locator(selector).first
                count = await button.count()
                if count == 0:
                    continue
                if not await button.is_visible():
                    continue

                await button.scroll_into_view_if_needed()
                await page.wait_for_timeout(250)
                label = await _locator_label(button)
                if selector in {
                    "[class*='bv-content-pagination' i] button",
                    "[class*='bv-content-pagination' i] a",
                    "[class*='pagination'] a:last-child",
                    "[class*='pagination'] button:last-child",
                    "button[aria-label*='next' i]",
                    "a[aria-label*='next' i]",
                } and not _looks_like_review_trigger_label(label):
                    continue

                _core_debug("load_more_try", selector=selector, label=label)

                if await click_one(button):
                    await page.wait_for_timeout(1200 if zero_progress_rounds < 2 else 2200)
                    clicked = True
                    _core_debug("load_more_ok", selector=selector, label=label)
                    break

                _core_debug("load_more_fail", selector=selector, label=label, error="all click strategies failed")
            except Exception as exc:
                _core_debug("load_more_fail", selector=selector, error=str(exc))

        await page.mouse.wheel(0, 3000)
        await page.wait_for_timeout(900 if zero_progress_rounds < 2 else 1600)

        new_count = await get_visible_review_count(page)
        _core_debug(
            "load_more_status",
            round=step + 1,
            new_count=new_count,
            clicked=clicked,
            zero_progress_rounds=zero_progress_rounds,
        )

        if new_count > last_count:
            last_count = new_count
            zero_progress_rounds = 0
            continue

        if clicked:
            await page.wait_for_timeout(1200 if zero_progress_rounds < 2 else 2200)
            delayed_count = await get_visible_review_count(page)
            _core_debug(
                "load_more_delayed_check",
                round=step + 1,
                delayed_count=delayed_count,
                last_count=last_count,
            )
            if delayed_count > last_count:
                last_count = delayed_count
                zero_progress_rounds = 0
                continue

        zero_progress_rounds += 1
        if zero_progress_rounds >= max_zero_progress_rounds:
            _core_debug("load_more_stop", reason="no_progress", final_count=last_count)
            break


async def extract_comments_from_page(
    page: Page,
    page_url: str,
    platform: str,
    max_comments: int,
) -> list[dict[str, Any]]:
    selector = ", ".join(COMMENT_SELECTORS)
    cards = page.locator(selector)
    count = await cards.count()
    _core_debug(
        "extract_start",
        target="page",
        url=page_url,
        platform=platform,
        candidate_count=count,
    )

    results: list[dict[str, Any]] = []
    seen: set[str] = set()

    # Schema-based pass (BV / itemprop=review / data-review-id). Skipped
    # entirely if no card matches — the density heuristic below picks up
    # the slack on truly generic sites.
    scan_limit = min(count, max(max_comments * 5, 250))

    for idx in range(scan_limit):
        if len(results) >= max_comments:
            break

        card = cards.nth(idx)
        try:
            raw_text = clean_text(await card.inner_text())
            _core_debug(f"candidate_{idx}", text=raw_text[:800], length=len(raw_text))
        except Exception as exc:
            _core_debug(f"candidate_{idx}_error", error=str(exc))
            continue

        if len(raw_text) < 40:
            continue
        if looks_like_aggregate_block(raw_text):
            continue

        lowered = raw_text.lower()
        if any(noise in lowered for noise in ("privacy policy", "terms of service", "track my order", "advertised offers")):
            continue

        author = await text_from_first(card, AUTHOR_SELECTORS)
        title_hint = await text_from_first(card, TITLE_SELECTORS)
        timestamp_hint = await text_from_first(card, TIME_SELECTORS)
        likes_text = await text_from_first(card, LIKE_SELECTORS)

        title, timestamp, body_text = parse_review_fields(
            raw_text=raw_text,
            author_hint=author,
            title_hint=title_hint,
            timestamp_hint=timestamp_hint,
        )

        if len(body_text) < 30:
            continue
        if not author and not title and not timestamp:
            continue

        unique_key = body_text.lower()[:500]
        if unique_key in seen:
            continue
        seen.add(unique_key)

        item = {
            "text": body_text,
            "author": author,
            "timestamp": timestamp,
            "likes": parse_int_from_text(likes_text),
            "title": title,
            "sourceUrl": page_url,
            "platform": platform,
        }
        _core_debug(
            f"candidate_{idx}_accepted",
            author=author,
            title=title,
            timestamp=timestamp,
            likes=item["likes"],
            text_preview=body_text[:300],
        )
        results.append(item)

    # Density-heuristic fallback. Only kicks in when the schema-based pass
    # produced nothing — a typical generic blog/forum/SaaS-widget page has
    # zero `[itemprop=review]` / BV cards but a clear repeated-sibling
    # cluster of comment nodes. Lazy-import keeps the module out of the
    # call path on platforms that always succeed via the schema pass.
    if not results:
        from .density import extract_by_density

        density_candidates = await extract_by_density(page, max_comments)
        for candidate in density_candidates:
            if len(results) >= max_comments:
                break

            raw_text = clean_text(candidate.get("text") or "")
            if len(raw_text) < 40:
                continue
            if looks_like_aggregate_block(raw_text):
                continue

            author_hint = clean_text(candidate.get("author") or "") or None
            timestamp_hint = clean_text(candidate.get("timestamp") or "") or None
            likes_text = clean_text(candidate.get("likes_text") or "") or None

            title, timestamp, body_text = parse_review_fields(
                raw_text=raw_text,
                author_hint=author_hint,
                title_hint=None,
                timestamp_hint=timestamp_hint,
            )

            if len(body_text) < 30:
                continue
            # Density path is permissive: a structurally-clustered node
            # with body text but no detectable author/time still counts,
            # because the density score already required *some* author/time
            # signal to exist somewhere in the cluster sample.

            unique_key = body_text.lower()[:500]
            if unique_key in seen:
                continue
            seen.add(unique_key)

            results.append({
                "text": body_text,
                "author": author_hint,
                "timestamp": timestamp,
                "likes": parse_int_from_text(likes_text),
                "title": title,
                "sourceUrl": page_url,
                "platform": platform,
            })

        _core_debug(
            "density_fallback_done",
            url=page_url,
            platform=platform,
            density_candidates=len(density_candidates),
            density_accepted=len(results),
        )

    _core_debug(
        "extract_done",
        target="page",
        url=page_url,
        platform=platform,
        normalized_count=len(results),
    )
    return results


def _build_launch_args(transport_workaround: str | None = None) -> list[str]:
    args = [
        "--disable-gpu",
        "--no-sandbox",
        "--disable-blink-features=AutomationControlled",
        "--window-size=1366,768",
    ]
    if transport_workaround == "disable_http2":
        args.append("--disable-http2")
    return args


def _build_context_options() -> dict[str, Any]:
    return {
        "user_agent": DEFAULT_USER_AGENT,
        "locale": "en-US",
        "timezone_id": "America/Chicago",
        "ignore_https_errors": True,
        "viewport": {"width": 1366, "height": 768},
        "screen": {"width": 1366, "height": 768},
        "device_scale_factor": 1,
        "is_mobile": False,
        "has_touch": False,
        "color_scheme": "light",
        "extra_http_headers": {
            "Accept-Language": "en-US,en;q=0.9",
            "Upgrade-Insecure-Requests": "1",
        },
    }


def _navigation_profiles() -> list[dict[str, str | None]]:
    return [
        {"label": "chromium_default", "browser_channel": None, "transport_workaround": None},
        {"label": "chromium_disable_http2", "browser_channel": None, "transport_workaround": "disable_http2"},
        {"label": "chrome_default", "browser_channel": "chrome", "transport_workaround": None},
        {"label": "chrome_disable_http2", "browser_channel": "chrome", "transport_workaround": "disable_http2"},
        {"label": "msedge_default", "browser_channel": "msedge", "transport_workaround": None},
        {"label": "msedge_disable_http2", "browser_channel": "msedge", "transport_workaround": "disable_http2"},
    ]


async def _launch_browser(
    config: ScrapeConfig,
    playwright: Any | None = None,
    transport_workaround: str | None = None,
    browser_channel: str | None = None,
) -> tuple[Any, Browser, BrowserContext, Page]:
    if playwright is None:
        playwright = await async_playwright().start()
    browser = await playwright.chromium.launch(
        headless=config.headless,
        args=_build_launch_args(transport_workaround),
        channel=browser_channel,
    )
    context = await browser.new_context(**_build_context_options())
    page = await context.new_page()
    return playwright, browser, context, page


async def _close_browser(
    playwright: Any | None,
    browser: Browser | None,
    context: BrowserContext | None,
    page: Page | None,
) -> None:
    if page is not None:
        await page.close()
    if context is not None:
        await context.close()
    if browser is not None:
        await browser.close()
    if playwright is not None:
        await playwright.stop()


async def _goto_with_wait_strategy(
    page: Page,
    url: str,
    attempt_label: str,
) -> Response | None:
    _core_debug("goto_attempt_start", url=url, attempt=attempt_label, wait_until="commit", timeout_ms=45000)
    goto_response = await page.goto(url, wait_until="commit", timeout=45000)
    _core_debug(
        "goto_attempt_commit",
        url=url,
        attempt=attempt_label,
        response_url=goto_response.url if goto_response else None,
        response_status=goto_response.status if goto_response else None,
        response_ok=goto_response.ok if goto_response else None,
        page_url=page.url,
    )
    try:
        await page.wait_for_load_state("domcontentloaded", timeout=25000)
        _core_debug("goto_attempt_domcontentloaded", url=url, attempt=attempt_label, page_url=page.url)
    except PlaywrightTimeoutError:
        _core_debug("goto_attempt_domcontentloaded_timeout", url=url, attempt=attempt_label, page_url=page.url)
    return goto_response


async def _retry_goto_with_navigation_profile(
    page: Page | None,
    browser: Browser | None,
    context: BrowserContext | None,
    playwright: Any | None,
    config: ScrapeConfig,
    url: str,
    captured_bazaarvoice_payloads: list[dict[str, Any]],
    response_tasks: list[asyncio.Task[Any]],
    profile: dict[str, str | None],
) -> tuple[Any, Browser, BrowserContext, Page, Response | None]:
    await _drain_response_tasks(response_tasks)
    response_tasks.clear()
    captured_bazaarvoice_payloads.clear()
    await _close_browser(None, browser, context, page)

    playwright, browser, context, page = await _launch_browser(
        config,
        playwright=playwright,
        transport_workaround=profile.get("transport_workaround"),
        browser_channel=profile.get("browser_channel"),
    )
    # See note in scrape_reviews — the listener is unconditional (no-op on
    # non-BV URLs) so that "Generic" sites with embedded BV widgets still
    # recover their reviews after a navigation profile retry.
    register_bazaarvoice_response_capture(page, captured_bazaarvoice_payloads, response_tasks)
    _core_debug("goto_retry_start", url=url, profile=profile)
    goto_response = await _goto_with_wait_strategy(page, url, attempt_label=profile.get("label") or "retry")
    _core_debug(
        "goto_retry_done",
        url=url,
        response_url=goto_response.url if goto_response else None,
        response_status=goto_response.status if goto_response else None,
        response_ok=goto_response.ok if goto_response else None,
        page_url=page.url,
        profile=profile,
    )
    return playwright, browser, context, page, goto_response


async def scrape_reviews(url: str, config: ScrapeConfig) -> ScrapeResult:
    platform = config.platform or "Generic"
    is_bv_like = platform in BV_LIKE_PLATFORMS
    _core_debug(
        "start",
        url=url,
        platform=platform,
        max_comments=config.max_comments,
        scroll_rounds=config.scroll_rounds,
        headless=config.headless,
        is_bv_like=is_bv_like,
    )

    playwright: Any | None = None
    browser: Browser | None = None
    context: BrowserContext | None = None
    page: Page | None = None
    debug_html_by_stage: dict[str, str] = {}
    debug_screenshot_by_stage: dict[str, bytes] = {}
    diagnostics_by_stage: dict[str, dict[str, Any]] = {}
    captured_bazaarvoice_payloads: list[dict[str, Any]] = []
    response_tasks: list[asyncio.Task[Any]] = []
    goto_response: Response | None = None
    navigation_profile_label = "chromium_default"

    try:
        playwright, browser, context, page = await _launch_browser(config)
        # Always register the BV response listener — the listener itself
        # short-circuits on non-BV URLs via `is_bazaarvoice_review_response`,
        # so this is a zero-cost no-op for sites that don't use BV. We
        # discovered (via JB Hi-Fi etc.) that some retailers detect as
        # `platform=Generic` but their review widget IS Bazaarvoice; the
        # listener is the only path that recovers their reviews. Only the
        # button-clicking flow below stays gated on BV_LIKE_PLATFORMS.
        register_bazaarvoice_response_capture(page, captured_bazaarvoice_payloads, response_tasks)
        _core_debug("goto_start", url=url)
        try:
            goto_response = await _goto_with_wait_strategy(page, url, attempt_label=navigation_profile_label)
        except PlaywrightError as exc:
            error_text = str(exc)
            reason = _extract_protocol_error_reason(error_text)
            _core_debug("goto_error", url=url, reason=reason, error=error_text)
            if _is_retryable_goto_reason(reason):
                retry_error_text = error_text
                retry_succeeded = False
                for profile in _navigation_profiles()[1:]:
                    try:
                        playwright, browser, context, page, goto_response = await _retry_goto_with_navigation_profile(
                            page=page,
                            browser=browser,
                            context=context,
                            playwright=playwright,
                            config=config,
                            url=url,
                            captured_bazaarvoice_payloads=captured_bazaarvoice_payloads,
                            response_tasks=response_tasks,
                            profile=profile,
                        )
                        navigation_profile_label = profile.get("label") or navigation_profile_label
                        retry_succeeded = True
                        break
                    except PlaywrightError as retry_exc:
                        retry_error_text = str(retry_exc)
                        _core_debug(
                            "goto_retry_error",
                            url=url,
                            profile=profile,
                            reason=_extract_protocol_error_reason(retry_error_text),
                            error=retry_error_text,
                        )
                        continue
                if not retry_succeeded:
                    await _raise_goto_failure(page, url, "goto_retry", retry_error_text)
            else:
                await _raise_goto_failure(page, url, "goto", error_text)
        _core_debug(
            "goto_done",
            url=url,
            response_url=goto_response.url if goto_response else None,
            response_status=goto_response.status if goto_response else None,
            response_ok=goto_response.ok if goto_response else None,
            page_url=page.url,
            navigation_profile=navigation_profile_label,
        )
        await page.wait_for_timeout(1500)
        _core_debug("post_goto_wait_done", url=url)
        after_goto_diagnostics = await _record_stage_debug_artifacts(
            page,
            "after_goto",
            config,
            debug_html_by_stage,
            debug_screenshot_by_stage,
            diagnostics_by_stage,
            goto_response=goto_response,
            navigation_profile_label=navigation_profile_label,
        )
        await ensure_not_blocked_page(page, url, "after_goto")
        await ensure_page_not_empty(page, url, "after_goto", diagnostics=after_goto_diagnostics)

        try:
            _core_debug("networkidle_wait_start", url=url)
            await page.wait_for_load_state("networkidle", timeout=5000)
            _core_debug("networkidle_wait_done", url=url)
        except PlaywrightTimeoutError:
            _core_debug("networkidle_timeout", url=url)

        after_networkidle_diagnostics = await _record_stage_debug_artifacts(
            page,
            "after_networkidle",
            config,
            debug_html_by_stage,
            debug_screenshot_by_stage,
            diagnostics_by_stage,
            goto_response=goto_response,
            navigation_profile_label=navigation_profile_label,
        )
        await ensure_not_blocked_page(page, url, "after_networkidle")
        await ensure_page_not_empty(page, url, "after_networkidle", diagnostics=after_networkidle_diagnostics)
        await scroll_for_comments(page, config.scroll_rounds, config.scroll_pause_ms, cancel_event=config.cancel_event)
        await ensure_not_blocked_page(page, url, "after_initial_scroll")
        await _record_stage_debug_artifacts(
            page,
            "after_initial_scroll",
            config,
            debug_html_by_stage,
            debug_screenshot_by_stage,
            diagnostics_by_stage,
            goto_response=goto_response,
            navigation_profile_label=navigation_profile_label,
        )

        # The jump-to-#pdp-ratings-reviews → click-reviews-entry →
        # wait-for-review-cards → load-more-reviews chain is BV / BestBuy
        # specific. For truly generic sites we just rely on the prior
        # `scroll_for_comments` pass + `extract_comments_from_page` fallback
        # heuristics — those steps would otherwise spend several seconds
        # clicking buttons that don't exist.
        if is_bv_like:
            await jump_to_reviews(page)
            await _record_stage_debug_artifacts(
                page,
                "after_jump_to_reviews",
                config,
                debug_html_by_stage,
                debug_screenshot_by_stage,
                diagnostics_by_stage,
                goto_response=goto_response,
                navigation_profile_label=navigation_profile_label,
            )
            clicked_reviews_entry = await click_reviews_entry(page)
            await ensure_not_blocked_page(page, url, "after_click_reviews_entry")
            await _record_stage_debug_artifacts(
                page,
                "after_click_reviews_entry",
                config,
                debug_html_by_stage,
                debug_screenshot_by_stage,
                diagnostics_by_stage,
                goto_response=goto_response,
                navigation_profile_label=navigation_profile_label,
            )

            await scroll_for_comments(page, 3, 900, distance=3200, cancel_event=config.cancel_event)
            review_cards_ready = await wait_for_review_cards(page)
            await ensure_not_blocked_page(page, url, "after_wait_for_review_cards")
            await _record_stage_debug_artifacts(
                page,
                "after_wait_for_review_cards",
                config,
                debug_html_by_stage,
                debug_screenshot_by_stage,
                diagnostics_by_stage,
                goto_response=goto_response,
                navigation_profile_label=navigation_profile_label,
            )

            if not review_cards_ready and clicked_reviews_entry:
                _core_debug("review_cards_retry", reason="entry_clicked_but_cards_missing")
                await click_reviews_entry(page)
                await page.wait_for_timeout(1200)
                review_cards_ready = await wait_for_review_cards(page)
                await _record_stage_debug_artifacts(
                    page,
                    "after_retry_click_reviews_entry",
                    config,
                    debug_html_by_stage,
                    debug_screenshot_by_stage,
                    diagnostics_by_stage,
                    goto_response=goto_response,
                    navigation_profile_label=navigation_profile_label,
                )

            await load_more_reviews(page, target_count=config.max_comments, max_rounds=20, cancel_event=config.cancel_event)
            await ensure_not_blocked_page(page, url, "after_load_more")
            await _record_stage_debug_artifacts(
                page,
                "after_load_more",
                config,
                debug_html_by_stage,
                debug_screenshot_by_stage,
                diagnostics_by_stage,
                goto_response=goto_response,
                navigation_profile_label=navigation_profile_label,
            )
        else:
            # Generic catch-all path. The scroll_for_comments pass above
            # already brought lazy-loaded content into the viewport; this
            # block goes one step further and emulates user-style
            # interaction — repeated scroll-to-bottom plus clicking any
            # visible "Load more" / "Next page" / "Show all" affordance —
            # so paginated comment lists actually expand. Pure scroll-only
            # pages are handled fine too: the loop just falls through to
            # the no-progress exit when no buttons match.
            from .generic_expansion import expand_generic_content

            expansion_diag = await expand_generic_content(
                page,
                deadline_seconds=45.0,
                cancel_event=config.cancel_event,
            )
            _core_debug("generic_expansion_done", **expansion_diag)
            await _record_stage_debug_artifacts(
                page,
                "after_generic_expansion",
                config,
                debug_html_by_stage,
                debug_screenshot_by_stage,
                diagnostics_by_stage,
                goto_response=goto_response,
                navigation_profile_label=navigation_profile_label,
            )
            await ensure_not_blocked_page(page, url, "after_generic_expansion")

        await _drain_response_tasks(response_tasks)

        debug_html = debug_html_by_stage.get("after_load_more") or debug_html_by_stage.get("after_initial_scroll")
        if config.save_debug_html and not debug_html:
            debug_html = await page.content()
        reviews = await extract_comments_from_page(
            page=page,
            page_url=url,
            platform=platform,
            max_comments=config.max_comments,
        )
        # Merge any captured BV reviews regardless of `is_bv_like`. The
        # listener only ever fires on BV-host responses, so an empty
        # `captured_bazaarvoice_payloads` means the page genuinely had no
        # BV traffic and this branch is skipped. A non-empty list means
        # the page IS BV-powered (often a Generic-classified retailer
        # like JB Hi-Fi) and we want the reviews even though no BV
        # button-clicks happened.
        if captured_bazaarvoice_payloads:
            network_reviews = normalize_bazaarvoice_payload_reviews(
                captured_payloads=captured_bazaarvoice_payloads,
                page_url=url,
                platform=platform,
                max_comments=config.max_comments,
                parse_review_fields=parse_review_fields,
                looks_like_aggregate_block=looks_like_aggregate_block,
            )
            if network_reviews:
                reviews = _dedupe_review_dicts(reviews + network_reviews, max_comments=config.max_comments)
            _core_debug(
                "network_fallback_used",
                platform=platform,
                is_bv_like=is_bv_like,
                payload_count=len(captured_bazaarvoice_payloads),
                normalized_count=len(network_reviews),
                merged_count=len(reviews),
            )
        return ScrapeResult(
            reviews=reviews,
            debug_html=debug_html,
            debug_html_by_stage=debug_html_by_stage,
            debug_screenshot_by_stage=debug_screenshot_by_stage,
            diagnostics_by_stage=diagnostics_by_stage,
        )
    finally:
        await _drain_response_tasks(response_tasks)
        await _close_browser(playwright, browser, context, page)
