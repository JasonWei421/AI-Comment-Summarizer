# ApifyActor

This package contains an Apify Actor wrapper for running the project's internal
Playwright-based scraping pipeline in an Apify environment.

It is separate from the `apify/` comment-router actor. This package wraps the
local scraper implementation; the `apify/` actor routes to downstream Apify
Store actors.

## What It Does

- Reads an Apify Actor input payload containing a target URL.
- Runs the internal Playwright scraper with a `ScrapeConfig`.
- Writes optional debug artifacts such as HTML snapshots, screenshots, and
  diagnostics.
- Pushes scraped comments or reviews to the Apify dataset.

## Core Modules

- `apify_main.py` - Apify runtime entrypoint.
- `main.py` - minimal wrapper around `apify_main.main()`.
- `cli_main.py` - local CLI runner for the same scraper.

Additional docs:

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)
- [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md)

## Local CLI Usage

```bash
cd "Backend Development"
python -m ApifyActor.cli_main \
  --url "https://example.com" \
  --platform "Generic" \
  --max-comments 100 \
  --output-json /tmp/reviews.json \
  --save-debug-html
```

The command writes a JSON array to `--output-json`. Debug files are written next
to the output file when `--save-debug-html` is enabled.

## Apify Cloud Usage

On Apify Cloud, the entrypoint function is `ApifyActor/apify_main.py:main`.

Common input fields:

- `pageUrl`, `url`, or `startUrls[0].url`.
- `platform`, defaulting to `Generic`.
- `maxComments` or `maxItems`, defaulting to `100`.
- `scrollRounds`, defaulting to `8`.
- `scrollPauseMs`, defaulting to `1200`.
