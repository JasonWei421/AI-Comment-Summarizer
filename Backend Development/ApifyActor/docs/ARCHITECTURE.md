# ApifyActor – Architecture

This module contains the **Apify Cloud entrypoint** for running our internal Playwright-based deep scraper (`Scraper.deep.playwright.scrape_reviews`) on Apify infrastructure.

## What this actor does

1. Reads Actor input (`pageUrl` / `url` / `startUrls`, plus optional settings such as `platform`, `maxComments`, scroll tuning).
2. Builds a `ScrapeConfig` and runs the Playwright scraper (`scrape_reviews`).
3. Writes debugging artifacts (HTML snapshots, screenshots, diagnostics) into Apify's key-value store.
4. Pushes the final `reviews` list into Apify's default dataset.

## Main modules

- `apify_main.py`
  - The Apify Actor runtime entrypoint.
  - Adapts Python logging to `Actor.log` so logs appear in Apify Console.
  - Persists debug artifacts via `Actor.set_value()`.

- `main.py`
  - Thin `__main__` wrapper that runs `apify_main.main()`.

- `cli_main.py`
  - Local CLI for running the same Playwright scraping pipeline without Apify.
  - Writes JSON output (and optional debug files) to your filesystem.

## Input contract

The actor accepts many shapes, but the canonical ones are:

- `pageUrl`: target URL
- `platform`: platform hint (default `Generic`)
- `maxComments` / `maxItems`: maximum comments/reviews
- `scrollRounds`, `scrollPauseMs`: Playwright scrolling controls

## Output

- Default dataset items: `result.reviews` (list of dict-like review/comment items).
- Key-value store: debug files such as `debug_<stage>.html`, `debug_<stage>.png`, and diagnostics JSON.

## Store debug artifacts

Many targets are bot-protected or have dynamic UIs. When scraping fails, the stored HTML/screenshot artifacts make it possible to diagnose:

- whether a blocker page appeared,
- which stage failed (navigation vs clicking vs extraction),
- what content was visible in the DOM at failure time.

