"""Local CLI wrapper for the Playwright deep scraper.

This is not an Apify actor entrypoint. Instead, it runs the same underlying
scraper code locally and writes results to disk.

This is useful for development and debugging:
- Local runs are faster to iterate on than pushing to Apify Cloud.
- When a target blocks scraping, writing HTML/screenshot/diagnostic artifacts
  next to the JSON output makes debugging much easier.

See `README.md` and `docs/` in this folder for usage notes.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from Scraper.config.playwright_models import ScrapeConfig
from Scraper.deep.playwright import BlockedPageError, PageLoadError, scrape_reviews


def _build_parser() -> argparse.ArgumentParser:
    """Build the argument parser for the local CLI."""
    parser = argparse.ArgumentParser(description="Local CLI entry for Playwright review scraping.")
    parser.add_argument("--url", required=True, help="Target page URL.")
    parser.add_argument("--platform", default="Generic", help="Platform hint, default is Generic.")
    parser.add_argument("--max-comments", type=int, default=100, help="Maximum number of reviews to return.")
    parser.add_argument("--scroll-rounds", type=int, default=8, help="Initial scroll rounds before review extraction.")
    parser.add_argument("--scroll-pause-ms", type=int, default=1200, help="Pause between scroll rounds in milliseconds.")
    parser.add_argument("--headless", dest="headless", action="store_true", default=True, help="Run browser in headless mode.")
    parser.add_argument("--no-headless", dest="headless", action="store_false", help="Run browser with a visible window.")
    parser.add_argument("--output-json", required=True, help="Path to write the JSON review array.")
    parser.add_argument("--save-debug-html", action="store_true", help="Persist the post-click page HTML to disk.")
    return parser


def _derive_debug_html_path(output_json: Path) -> Path:
    """Path for the single combined debug HTML snapshot (if enabled)."""
    return output_json.with_suffix(".debug.html")


def _derive_stage_debug_html_path(output_json: Path, stage: str) -> Path:
    """Path for a stage-specific HTML snapshot."""
    safe_stage = stage.replace("/", "_").replace("\\", "_").replace(" ", "_")
    return output_json.with_name(f"{output_json.stem}.{safe_stage}.html")


def _derive_stage_debug_png_path(output_json: Path, stage: str) -> Path:
    """Path for a stage-specific screenshot."""
    safe_stage = stage.replace("/", "_").replace("\\", "_").replace(" ", "_")
    return output_json.with_name(f"{output_json.stem}.{safe_stage}.png")


def _derive_diagnostics_json_path(output_json: Path) -> Path:
    """Path for the structured diagnostics JSON dump."""
    return output_json.with_name(f"{output_json.stem}.diagnostics.json")


async def _run_async(args: argparse.Namespace) -> int:
    """Run the scraper and write results + debug artifacts to disk."""
    output_path = Path(args.output_json).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    debug_html_path = _derive_debug_html_path(output_path) if args.save_debug_html else None
    config = ScrapeConfig(
        platform=args.platform,
        max_comments=args.max_comments,
        scroll_rounds=args.scroll_rounds,
        scroll_pause_ms=args.scroll_pause_ms,
        headless=args.headless,
        save_debug_html=args.save_debug_html,
        debug_html_path=str(debug_html_path) if debug_html_path else None,
        source_url=args.url,
    )

    try:
        result = await scrape_reviews(args.url, config)
    except BlockedPageError as exc:
        print(f"Blocked page detected: {exc}", file=sys.stderr)
        if args.save_debug_html and exc.html and debug_html_path:
            debug_html_path.write_text(exc.html, encoding="utf-8")
            print(f"Blocked HTML saved to {debug_html_path}", file=sys.stderr)
        return 2
    except PageLoadError as exc:
        # Persist failure artifacts (HTML, screenshot, diagnostics) when available.
        print(f"Page load failed: {exc}", file=sys.stderr)
        if exc.diagnostics.get("goto_error"):
            print(f"Goto error detail: {exc.diagnostics['goto_error']}", file=sys.stderr)
        if args.save_debug_html and exc.html and debug_html_path:
            debug_html_path.write_text(exc.html, encoding="utf-8")
            print(f"Failure HTML saved to {debug_html_path}", file=sys.stderr)
        if args.save_debug_html and exc.screenshot_bytes:
            screenshot_path = output_path.with_name(f"{output_path.stem}.{exc.stage}.png")
            screenshot_path.write_bytes(exc.screenshot_bytes)
            print(f"Failure screenshot saved to {screenshot_path}", file=sys.stderr)
        if args.save_debug_html and exc.diagnostics:
            diagnostics_path = _derive_diagnostics_json_path(output_path)
            diagnostics_path.write_text(json.dumps({exc.stage: exc.diagnostics}, indent=2, ensure_ascii=False), encoding="utf-8")
            print(f"Failure diagnostics saved to {diagnostics_path}", file=sys.stderr)
        return 3

    output_path.write_text(json.dumps(result.reviews, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Wrote {len(result.reviews)} reviews to {output_path}")

    if args.save_debug_html and result.debug_html and debug_html_path:
        debug_html_path.write_text(result.debug_html, encoding="utf-8")
        print(f"Saved debug HTML to {debug_html_path}")

    if args.save_debug_html and result.debug_html_by_stage:
        for stage, html in result.debug_html_by_stage.items():
            stage_path = _derive_stage_debug_html_path(output_path, stage)
            stage_path.write_text(html, encoding="utf-8")
        print(f"Saved {len(result.debug_html_by_stage)} staged debug HTML snapshots next to {output_path}")

    if args.save_debug_html and result.debug_screenshot_by_stage:
        for stage, screenshot in result.debug_screenshot_by_stage.items():
            stage_path = _derive_stage_debug_png_path(output_path, stage)
            stage_path.write_bytes(screenshot)
        print(f"Saved {len(result.debug_screenshot_by_stage)} staged screenshots next to {output_path}")

    if args.save_debug_html and result.diagnostics_by_stage:
        diagnostics_path = _derive_diagnostics_json_path(output_path)
        diagnostics_path.write_text(
            json.dumps(result.diagnostics_by_stage, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        print(f"Saved diagnostics JSON to {diagnostics_path}")

    return 0


def main() -> int:
    """CLI entrypoint."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = _build_parser().parse_args()
    return asyncio.run(_run_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
