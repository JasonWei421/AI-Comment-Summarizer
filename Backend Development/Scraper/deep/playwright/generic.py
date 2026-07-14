"""
Generic deep Playwright adapter.

This module intentionally stays thin: the reusable browser interaction and
review extraction logic lives in `core.py`, while this adapter keeps the
existing backend deep interface stable by converting the shared result into
`CommentItem` objects.

The status returned alongside the items lets the caller distinguish
"the page genuinely has no comments" from "the page blocked us / errored
out" — `_deep_generic` uses this to skip cache writes that would otherwise
poison subsequent attempts at a transiently-blocked URL.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Literal

from ...config.playwright_models import ScrapeConfig
from ...config.platform_config import get_platform_config
from ...config.scraper_models import CommentItem
from ...utils.scraper_utils import dedupe_comments
from .exceptions import BlockedPageError, PageLoadError
from .core import scrape_reviews

logger = logging.getLogger(__name__)


GenericStatus = Literal["ok", "blocked", "page_load_error", "empty", "error"]


@dataclass(slots=True)
class GenericScrapeOutcome:
    items: list[CommentItem]
    status: GenericStatus
    reason: str = ""

    @property
    def is_cacheable(self) -> bool:
        # Never cache a transient block / error — re-attempts after the block
        # lifts must be allowed to repopulate the cache.
        return self.status in {"ok", "empty"}


def _generic_pw_debug(stage: str, **fields):
    logger.info("[GENERIC PW DEBUG][%s] %s", stage, fields)


def scrape_generic_with_playwright(
    page_url: str,
    max_comments: int = 100,
    cancel_event=None,
    platform: str = "Generic",
) -> GenericScrapeOutcome:
    platform_scroll = get_platform_config(platform).get("scroll", {})
    scroll_rounds = max(
        min(int(platform_scroll.get("max_rounds", 20)), 36),
        min(36, max(12, (max_comments // 25) * 4)),
    )
    scroll_pause_ms = int(platform_scroll.get("wait_ms", 1800))

    config = ScrapeConfig(
        platform=platform,
        max_comments=max_comments,
        scroll_rounds=scroll_rounds,
        scroll_pause_ms=scroll_pause_ms,
        headless=True,
        cancel_event=cancel_event,
        save_debug_html=False,
        source_url=page_url,
    )

    _generic_pw_debug(
        "start",
        url=page_url,
        platform=platform,
        max_comments=max_comments,
        scroll_rounds=scroll_rounds,
        scroll_pause_ms=scroll_pause_ms,
    )

    try:
        result = asyncio.run(scrape_reviews(page_url, config))
    except BlockedPageError as exc:
        _generic_pw_debug(
            "blocked",
            url=page_url,
            platform=platform,
            blocked_stage=exc.stage,
            reason=exc.reason,
        )
        return GenericScrapeOutcome(items=[], status="blocked", reason=exc.reason or exc.stage)
    except PageLoadError as exc:
        _generic_pw_debug(
            "page_load_error",
            url=page_url,
            platform=platform,
            stage=exc.stage,
            reason=exc.reason,
        )
        return GenericScrapeOutcome(items=[], status="page_load_error", reason=exc.reason or exc.stage)
    except Exception as exc:
        _generic_pw_debug(
            "error",
            url=page_url,
            platform=platform,
            error_type=type(exc).__name__,
            error=str(exc),
        )
        return GenericScrapeOutcome(items=[], status="error", reason=type(exc).__name__)

    items = [_review_dict_to_comment_item(review) for review in result.reviews]
    deduped = dedupe_comments(items)[:max_comments]

    _generic_pw_debug(
        "done",
        url=page_url,
        platform=platform,
        review_count=len(result.reviews),
        comment_items=len(deduped),
    )

    return GenericScrapeOutcome(
        items=deduped,
        status="ok" if deduped else "empty",
    )


def _review_dict_to_comment_item(review: dict) -> CommentItem:
    likes = int(review.get("likes") or 0)
    title = review.get("title")
    metadata = {
        "platform": review.get("platform") or "Generic",
        "source": "playwright_core",
        "source_url": review.get("sourceUrl"),
    }
    if title:
        metadata["title"] = title

    return CommentItem(
        text=review.get("text", ""),
        likes=likes,
        score=likes,
        timestamp=review.get("timestamp"),
        user={
            "display_name": review.get("author"),
            "account_age_days": None,
            "country": None,
        },
        metadata=metadata,
    )
