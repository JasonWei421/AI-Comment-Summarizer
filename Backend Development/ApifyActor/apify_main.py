"""Apify Cloud entrypoint for our internal Playwright scraper.

This actor is used when we want to run the repository's Playwright-based deep
scraper (`Scraper.deep.playwright.scrape_reviews`) **on Apify Cloud**.

Key responsibilities:

1) Read actor input (URL + optional tuning knobs).
2) Configure `ScrapeConfig`.
3) Run Playwright scraping.
4) Persist debug artifacts (HTML, screenshots, diagnostics) to the actor
   key-value store.
5) Push extracted reviews/comments into the default dataset.

"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from apify import Actor

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from Scraper.config.playwright_models import ScrapeConfig
from Scraper.deep.playwright import BlockedPageError, PageLoadError, scrape_reviews


class _ActorLogHandler(logging.Handler):
    """A logging handler that forwards standard `logging` records to `Actor.log`.

    This keeps our existing modules (which use `logging.getLogger(__name__)`)
    visible in Apify Console.
    """

    def emit(self, record: logging.LogRecord) -> None:
        message = self.format(record)
        if record.levelno >= logging.ERROR:
            Actor.log.error(message)
        elif record.levelno >= logging.WARNING:
            Actor.log.warning(message)
        else:
            Actor.log.info(message)


def _configure_actor_logging() -> _ActorLogHandler:
    """Install an `_ActorLogHandler` on the root logger.

    Returns the handler so the caller can remove it on exit.
    """
    handler = _ActorLogHandler()
    handler.setLevel(logging.INFO)
    handler.setFormatter(logging.Formatter("%(message)s"))

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    root_logger.addHandler(handler)
    return handler


def _extract_page_url(actor_input: dict) -> str | None:
    """Extract the target URL from common Apify input shapes."""
    start_urls = actor_input.get("startUrls") or actor_input.get("start_urls") or []
    start_url = start_urls[0].get("url") if start_urls else None
    return actor_input.get("pageUrl") or actor_input.get("url") or start_url


async def main() -> None:
    """Apify Actor async entrypoint."""
    async with Actor:
        handler = _configure_actor_logging()
        try:
            actor_input = await Actor.get_input() or {}
            page_url = _extract_page_url(actor_input)
            if not page_url:
                raise ValueError("Missing pageUrl/url/startUrls in actor input.")

            config = ScrapeConfig(
                platform=actor_input.get("platform", "Generic"),
                max_comments=int(actor_input.get("maxComments") or actor_input.get("maxItems") or 100),
                scroll_rounds=int(actor_input.get("scrollRounds") or 8),
                scroll_pause_ms=int(actor_input.get("scrollPauseMs") or 1200),
                headless=Actor.configuration.headless,
                save_debug_html=True,
                source_url=page_url,
            )

            Actor.log.info(
                f"[APIFY ACTOR DEBUG][start] "
                f"{{'url': {page_url!r}, 'platform': {config.platform!r}, "
                f"'max_comments': {config.max_comments}, 'scroll_rounds': {config.scroll_rounds}}}"
            )

            try:
                result = await scrape_reviews(page_url, config)
            except BlockedPageError as exc:
                if exc.html:
                    key = f"blocked_page_{exc.stage}.html"
                    await Actor.set_value(key, exc.html, content_type="text/html")
                    Actor.log.info(
                        f"[APIFY ACTOR DEBUG][blocked_page_saved] "
                        f"{{'stage': {exc.stage!r}, 'reason': {exc.reason!r}, 'key': {key!r}}}"
                    )
                raise
            except PageLoadError as exc:
                # PageLoadError may include HTML, screenshot bytes and/or
                # structured diagnostics for the failed stage.
                if exc.html:
                    html_key = f"page_load_failure_{exc.stage}.html"
                    await Actor.set_value(html_key, exc.html, content_type="text/html")
                    Actor.log.info(
                        f"[APIFY ACTOR DEBUG][page_load_failure_saved] "
                        f"{{'stage': {exc.stage!r}, 'reason': {exc.reason!r}, 'key': {html_key!r}}}"
                    )
                if exc.screenshot_bytes:
                    png_key = f"page_load_failure_{exc.stage}.png"
                    await Actor.set_value(png_key, exc.screenshot_bytes, content_type='image/png')
                    Actor.log.info(
                        f"[APIFY ACTOR DEBUG][page_load_failure_screenshot_saved] "
                        f"{{'stage': {exc.stage!r}, 'key': {png_key!r}}}"
                    )
                if exc.diagnostics:
                    diagnostics_key = f"page_load_failure_{exc.stage}.json"
                    await Actor.set_value(diagnostics_key, exc.diagnostics, content_type="application/json")
                    Actor.log.info(
                        f"[APIFY ACTOR DEBUG][page_load_failure_diagnostics_saved] "
                        f"{{'stage': {exc.stage!r}, 'key': {diagnostics_key!r}}}"
                    )
                raise

            if result.debug_html:
                # Save the final post-click HTML snapshot to KV store.
                await Actor.set_value(
                    "debug_page_after_click.html",
                    result.debug_html,
                    content_type="text/html",
                )
                Actor.log.info(
                    "[APIFY ACTOR DEBUG][saved_debug_html] {'key': 'debug_page_after_click.html'}"
                )

            for stage, html in result.debug_html_by_stage.items():
                # Save stage-by-stage HTML snapshots to KV store.
                key = f"debug_{stage}.html"
                await Actor.set_value(key, html, content_type="text/html")
                Actor.log.info(
                    f"[APIFY ACTOR DEBUG][saved_debug_stage_html] "
                    f"{{'stage': {stage!r}, 'key': {key!r}}}"
                )

            for stage, screenshot in result.debug_screenshot_by_stage.items():
                # Save stage-by-stage screenshots to KV store.
                key = f"debug_{stage}.png"
                await Actor.set_value(key, screenshot, content_type="image/png")
                Actor.log.info(
                    f"[APIFY ACTOR DEBUG][saved_debug_stage_screenshot] "
                    f"{{'stage': {stage!r}, 'key': {key!r}}}"
                )

            if result.diagnostics_by_stage:
                # Save a single JSON object with per-stage diagnostics.
                await Actor.set_value(
                    "debug_stage_diagnostics.json",
                    result.diagnostics_by_stage,
                    content_type="application/json",
                )
                Actor.log.info(
                    f"[APIFY ACTOR DEBUG][saved_debug_stage_diagnostics] "
                    f"{{'stage_count': {len(result.diagnostics_by_stage)}}}"
                )

            if result.reviews:
                Actor.log.info(
                    f"[APIFY ACTOR DEBUG][push_data_start] "
                    f"{{'count': {len(result.reviews)}, 'first_item_preview': {result.reviews[0]!r}}}"
                )
            else:
                Actor.log.info(
                    f"[APIFY ACTOR DEBUG][empty_result] "
                    f"{{'url': {page_url!r}, 'platform': {config.platform!r}}}"
                )

            await Actor.push_data(result.reviews)
        finally:
            logging.getLogger().removeHandler(handler)
