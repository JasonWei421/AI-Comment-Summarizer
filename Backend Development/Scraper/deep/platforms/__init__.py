"""
Embedded review-platform adapters.

Each adapter probes raw_html for a specific UGC widget vendor (Bazaarvoice,
PowerReviews, Yotpo, Trustpilot, ...) and, when matched, calls that vendor's
public read API directly — bypassing headless-browser DOM scraping.

Adapter contract — every entry in `REVIEW_PLATFORM_ADAPTERS` is a callable:

    adapter(*, page_url: str, raw_html: str | None,
            max_comments: int, cancel_event=None) -> list[dict[str, Any]]

Returns review dicts in the standard `extract_comments_from_page` shape, or
`[]` when the adapter doesn't apply or the API call failed. **Never raises.**

Order matters: scraper_deep tries adapters in declaration order and uses the
first non-empty result. Vendors with cheap pre-filters (early reject for
non-matching pages) make the cumulative cost of "try everything" negligible.
"""

from __future__ import annotations

from typing import Any, Callable

from .bazaarvoice_api import try_bazaarvoice_api
from .powerreviews_api import try_powerreviews_api
from .yotpo_api import try_yotpo_api
from .trustpilot_api import try_trustpilot_api


# Type alias for documentation only.
ReviewPlatformAdapter = Callable[..., list[dict[str, Any]]]


REVIEW_PLATFORM_ADAPTERS: list[ReviewPlatformAdapter] = [
    try_bazaarvoice_api,
    try_powerreviews_api,
    try_yotpo_api,
    try_trustpilot_api,
]


def adapter_source_tag(adapter: ReviewPlatformAdapter) -> str:
    """Return a short identifier suitable for `metadata.source` tagging.

    e.g. `try_bazaarvoice_api` -> `bazaarvoice_api`
    """
    name = getattr(adapter, "__name__", "review_platform_api")
    if name.startswith("try_"):
        name = name[4:]
    return name


__all__ = [
    "REVIEW_PLATFORM_ADAPTERS",
    "ReviewPlatformAdapter",
    "adapter_source_tag",
    "try_bazaarvoice_api",
    "try_powerreviews_api",
    "try_yotpo_api",
    "try_trustpilot_api",
]
