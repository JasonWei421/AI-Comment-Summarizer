"""
Interactive expansion for Generic deep scrapes.

A single round of `scroll_for_comments` only surfaces whatever the page
initially renders. Many real-world pages keep additional comments behind
"Load more" buttons, "Next page" links, or pure infinite-scroll
IntersectionObservers — the user has to keep scrolling and clicking to
see them. This module drives the page that way: alternately scroll-to-
bottom and click any visible load-more affordance, until the page stops
growing or a wall-clock budget is exhausted.

Used only for the truly-generic catch-all path. BV-like platforms have
their own dedicated `click_reviews_entry` / `load_more_reviews` flow
that's better tuned for that ecosystem.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any

from playwright.async_api import Locator, Page, TimeoutError as PlaywrightTimeoutError


logger = logging.getLogger(__name__)


# Visible button/link text or aria-label that means "expose more
# comments". Order doesn't matter — any single match is enough. Kept
# intentionally loose so the same heuristic catches English and a few
# common Chinese equivalents on cross-locale stores.
LOAD_MORE_POSITIVE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.I) for p in (
        r"\bload\s+more\b",
        r"\bshow\s+more\b",
        r"\bsee\s+(more|all)\b",
        r"\bview\s+(more|all)\b",
        r"\bmore\s+(reviews?|comments?|posts?|replies)\b",
        r"\b(see|view|read)\s+all\s+(reviews?|comments?)\b",
        r"\bnext\s+page\b",
        r"\bolder\s+(comments?|posts?|reviews?)\b",
        r"\bshow\s+all\b",
        r"\bexpand\b",
        # Bare "next" — typically the arrow on a numeric pagination strip
        # (`Page 1 2 3 > Next`). Matches "next", "next ›", aria-label="Next".
        # Carousels / galleries / image strips also use "next" so the
        # negative pattern below excludes those contexts explicitly.
        r"\bnext\b",
        r"加载更多",
        r"查看更多",
        r"展开更多",
        r"显示更多",
        r"下一页",
        r"更多评论",
        r"更多回复",
    )
)

# Strong negatives that override any positive match. These look like
# "more X" text but don't get us more comments — they navigate away,
# open modals, fire commerce / auth actions, or advance a carousel /
# image gallery. Anything matching here is excluded even if it also
# matches a positive pattern.
#
# Ad / sponsored cards are the biggest false-positive source on
# review-aggregator pages. Their copy usually contains marketing
# language like "Get a quote for your next trip" or
# "Shop now" — the bare `\bnext\b` positive pattern matched
# "next trip" on a sponsored Fast Cover banner during a real
# productreview.com.au run, costing ~3.5s of click latency and
# one wasted no-progress slot before the loop gave up. The "ad" /
# "sponsored" / "promoted" tokens almost always appear in the
# label (often as the leading "Ad" badge), so a single regex
# guard catches the whole class.
LOAD_MORE_NEGATIVE_PATTERN = re.compile(
    r"\b("
    r"sign\s*in|signin|log\s*in|login|register|sign\s*up|signup|"
    r"add\s+to\s+(cart|wishlist|bag)|buy\s+now|cart|checkout|"
    r"share|tweet|facebook|twitter|email\b|print\b|copy\s+link|"
    r"subscribe|newsletter|"
    r"close|dismiss|cancel|skip|"
    r"prev|previous|first\s+page|"
    r"chat|contact|support|faq|"
    r"search|filter|sort\s+by|"
    # Ad / sponsored cards (see header comment).
    r"ad|advert|advertisement|sponsored|promoted|promotion|"
    r"get\s+a?\s*quote|shop\s+now|learn\s+more|"
    # Carousel / gallery / media-strip controls. "Next image" / "Next
    # photo" / "Next slide" / "Next video" are common labels that would
    # otherwise match the bare `\bnext\b` pattern above.
    r"image|photo|slide|slideshow|carousel|gallery|video|story"
    r")\b|"
    r"登录|注册|购物车|加入购物车|分享|订阅|广告|赞助",
    re.I,
)

# Selector that locates an element marked as the currently-active page
# inside a numeric pagination control. Covers the three most common
# patterns in modern UI libraries: ARIA, `.active` class, and
# `[aria-pressed="true"]` toggle buttons.
PAGINATION_ACTIVE_SELECTOR = (
    '[aria-current="page"], [aria-current="true"], [aria-pressed="true"], '
    '[class*="pagination" i] [class*="active" i]:not([class*="disabled" i]), '
    '[class*="pagin" i] [class*="current" i], '
    '[class*="paginat" i] .active:not(.disabled), '
    'nav .active:not(.disabled)'
)

# Acceptable labels for the "next" candidate found by the pagination
# strategy: pure number (next page index) or a small set of arrow-shaped
# tokens. Anything else is rejected as a false positive.
_PAGINATION_NEXT_LABEL_RE = re.compile(
    r"^\s*(?:\d+|[›»→>»‹]+|next(?:\s+page)?)\s*$",
    re.I,
)


def _expansion_debug(stage: str, **fields: Any) -> None:
    logger.info("[GENERIC EXPAND][%s] %s", stage, fields)


def _matches_load_more_label(label: str) -> bool:
    if not label:
        return False
    if LOAD_MORE_NEGATIVE_PATTERN.search(label):
        return False
    return any(pat.search(label) for pat in LOAD_MORE_POSITIVE_PATTERNS)


async def _document_height(page: Page) -> int:
    try:
        height = await page.evaluate("document.documentElement.scrollHeight || 0")
        return int(height) if height else 0
    except Exception:
        return 0


async def _scroll_to_bottom(page: Page) -> None:
    try:
        await page.evaluate(
            "window.scrollTo(0, document.documentElement.scrollHeight)"
        )
    except Exception:
        # Wheel-scroll fallback in case `evaluate` is blocked (rare,
        # mostly when the page is mid-navigation).
        try:
            await page.mouse.wheel(0, 8000)
        except Exception:
            pass


async def _candidate_label(locator: Locator) -> str:
    parts: list[str] = []
    try:
        text = await locator.inner_text(timeout=1500)
        if text:
            parts.append(text.strip())
    except (PlaywrightTimeoutError, Exception):
        pass
    for attr in ("aria-label", "title"):
        try:
            value = await locator.get_attribute(attr, timeout=1500)
            if value:
                parts.append(value.strip())
        except (PlaywrightTimeoutError, Exception):
            continue
    return " | ".join(p for p in parts if p)[:200]


async def _try_click_strategies(candidate: Locator) -> bool:
    """Three-step fallback chain mirroring core.click_one — many real
    'Load more' / 'Next page' buttons are overlapped by sticky headers
    or implemented as inert spans wrapping a real handler, so plain
    click() alone is not reliable."""
    try:
        await candidate.scroll_into_view_if_needed(timeout=2000)
    except Exception:
        pass
    for strategy in ("native", "force", "evaluate"):
        try:
            if strategy == "native":
                await candidate.click(timeout=4000)
            elif strategy == "force":
                await candidate.click(timeout=4000, force=True)
            else:
                await candidate.evaluate("(el) => el.click()")
            return True
        except Exception:
            continue
    return False


async def _click_pagination_next(
    page: Page,
    *,
    skip_labels: set[str],
) -> str | None:
    """
    Detect numeric pagination ('1 2 3 ... 248 249 >') and click the
    page link / arrow that comes immediately AFTER the currently-
    active page. This is the only reliable way to advance bare-number
    paginators where the labels are just digits, plus it gracefully
    catches arrow-only ">" / "›" buttons that don't carry English
    text and therefore wouldn't match the load-more pattern list.

    Tried before the generic load-more click so paginated review
    pages step page-by-page through their list rather than getting
    stuck on whichever button happens to come first in DOM order.
    """
    actives = page.locator(PAGINATION_ACTIVE_SELECTOR)
    try:
        count = await actives.count()
    except Exception:
        return None
    if count == 0:
        return None

    for i in range(min(count, 5)):
        active = actives.nth(i)
        # Following sibling that is itself clickable, OR contains a
        # clickable descendant. Covers both `<a aria-current> + <a>`
        # and `<li class=active><a/></li> + <li><a/></li>`.
        next_locator = active.locator(
            "xpath=following-sibling::*[1]/descendant-or-self::a[1] | "
            "following-sibling::*[1]/descendant-or-self::button[1] | "
            "following-sibling::a[1] | "
            "following-sibling::button[1]"
        )
        try:
            if await next_locator.count() == 0:
                continue
        except Exception:
            continue
        target = next_locator.first
        try:
            if not await target.is_visible():
                continue
        except Exception:
            continue

        label = await _candidate_label(target)
        if not label or not _PAGINATION_NEXT_LABEL_RE.match(label):
            continue
        if LOAD_MORE_NEGATIVE_PATTERN.search(label):
            continue
        # The label of a pagination-next click changes each round
        # (page 2 → 3 → 4 …) so skip-set hits are rare; they happen
        # mostly when we're stuck on the same arrow that doesn't
        # advance, in which case we should stop poking it.
        if label in skip_labels:
            continue

        if await _try_click_strategies(target):
            return label

    return None


async def _click_first_load_more_candidate(
    page: Page,
    *,
    skip_labels: set[str],
) -> str | None:
    """
    Locate the first visible button / link / role=button whose label
    matches a load-more pattern (and not a negative pattern), click it,
    and return the label. Returns None if no candidate is found.

    `skip_labels` lets the caller blacklist candidates that already
    fired without producing height growth — usually carousel arrows or
    duplicate-action buttons. Without this skip, the loop would keep
    re-clicking the same dead button each round and waste the budget.
    """
    selector = "button, a[href], [role='button']"
    candidates = page.locator(selector)
    try:
        total = await candidates.count()
    except Exception:
        return None

    # Cap iteration to avoid pathological pages with thousands of
    # clickables (utility-CSS frameworks generate plenty).
    scan_limit = min(total, 250)

    for i in range(scan_limit):
        candidate = candidates.nth(i)
        try:
            if not await candidate.is_visible():
                continue
        except Exception:
            continue

        label = await _candidate_label(candidate)
        if not _matches_load_more_label(label):
            continue
        if label in skip_labels:
            continue

        if await _try_click_strategies(candidate):
            return label

    return None


async def expand_generic_content(
    page: Page,
    *,
    deadline_seconds: float = 60.0,
    max_deadline_seconds: float = 120.0,
    grow_extension_seconds: float = 6.0,
    max_rounds: int = 25,
    no_progress_round_threshold: int = 3,
    cancel_event=None,
) -> dict[str, Any]:
    """
    Drive a page forward by alternating between scroll-to-bottom and
    clicking load-more affordances (numeric pagination first, generic
    "Load more / Show more / Next" second), until the page stops
    growing or we run out of time / rounds.

    Each round that produces height growth extends the wall-clock
    deadline by `grow_extension_seconds` (capped at `max_deadline_seconds`).
    This lets a paginated review section with 200+ entries actually
    finish loading without slowing the early-exit on simple pages —
    no growth means budget is not extended, so we hit the no-progress
    threshold cleanly.

    Two early-exit paths:
      - `cancel_event` set by caller (user cancellation)
      - deadline exceeded (defends against runaway feeds)
      - `no_progress_round_threshold` consecutive rounds with no height
        delta (the page genuinely has no more content to surface)

    Returns a small diagnostic dict the caller can log.
    """
    started_at = time.monotonic()
    deadline = started_at + deadline_seconds
    hard_deadline = started_at + max_deadline_seconds

    rounds_taken = 0
    no_progress = 0
    initial_height = await _document_height(page)
    last_height = initial_height
    last_clicked_label: str | None = None
    total_clicks = 0

    # Per-strategy skip sets. Pagination-next labels normally vary
    # round-by-round (page 2 → 3 → 4 …), so a hit here usually means
    # we're stuck on a dead arrow at the end of the list. Load-more
    # labels are constant per button, so a single failure is enough
    # to mark the candidate as dead for the rest of the run.
    pagination_skip: set[str] = set()
    load_more_skip: set[str] = set()

    _expansion_debug(
        "start",
        initial_height=initial_height,
        deadline_seconds=deadline_seconds,
        max_deadline_seconds=max_deadline_seconds,
        max_rounds=max_rounds,
    )

    while rounds_taken < max_rounds:
        if cancel_event is not None and cancel_event.is_set():
            _expansion_debug("cancel", rounds=rounds_taken)
            break
        if time.monotonic() > deadline:
            _expansion_debug("deadline", rounds=rounds_taken)
            break

        rounds_taken += 1

        # 1. Scroll to bottom — triggers IntersectionObserver-based
        #    infinite scroll patterns and brings any pagination /
        #    load-more control into the viewport so it becomes clickable.
        await _scroll_to_bottom(page)
        try:
            await page.wait_for_timeout(900)
        except Exception:
            break

        # 2a. Numeric-pagination strategy first (more specific, less
        #     prone to misclicks). Only fires when the page exposes an
        #     element marked as the active page; returns None on plain
        #     infinite-scroll layouts and falls through to load-more.
        clicked_label = await _click_pagination_next(page, skip_labels=pagination_skip)
        clicked_strategy: str = "pagination" if clicked_label else ""

        # 2b. Generic load-more / show-more / older-comments click.
        if not clicked_label:
            clicked_label = await _click_first_load_more_candidate(
                page, skip_labels=load_more_skip,
            )
            if clicked_label:
                clicked_strategy = "load_more"

        if clicked_label:
            last_clicked_label = clicked_label
            total_clicks += 1
            try:
                # Slightly longer wait after a click — new content
                # usually takes a network round-trip to arrive.
                await page.wait_for_timeout(1600)
            except Exception:
                break

        # 3. Measure progress. A height delta of 50 px is the noise
        #    floor; legitimate new content blocks add at least that much.
        new_height = await _document_height(page)
        grew = new_height > last_height + 50
        if grew:
            last_height = new_height
            no_progress = 0
            # Adaptive deadline: each productive round extends the
            # budget so paginated lists that consistently load new
            # content can run to completion. Capped at hard_deadline
            # so we never run away.
            deadline = min(hard_deadline, deadline + grow_extension_seconds)
        else:
            no_progress += 1
            # Mark the click that didn't grow as a dead-end for the
            # strategy that produced it. Carousel "Next" → blacklist
            # in load_more_skip; pagination dead-end arrow → blacklist
            # in pagination_skip.
            if clicked_label and clicked_strategy:
                if clicked_strategy == "pagination":
                    pagination_skip.add(clicked_label)
                else:
                    load_more_skip.add(clicked_label)

        _expansion_debug(
            "round",
            round=rounds_taken,
            new_height=new_height,
            grew=grew,
            no_progress=no_progress,
            strategy=clicked_strategy,
            label=clicked_label or "",
            deadline_remaining_s=max(0.0, deadline - time.monotonic()),
        )

        if no_progress >= no_progress_round_threshold:
            _expansion_debug("stop_no_progress", rounds=rounds_taken)
            break

    return {
        "rounds": rounds_taken,
        "initial_height": initial_height,
        "final_height": last_height,
        "growth_px": last_height - initial_height,
        "total_clicks": total_clicks,
        "last_clicked_label": last_clicked_label,
        "pagination_skip_count": len(pagination_skip),
        "load_more_skip_count": len(load_more_skip),
        "elapsed_s": round(time.monotonic() - started_at, 2),
    }
