# ApifyActor (run our Playwright scraper on Apify Cloud)

This contains the **Apify Actor entrypoint code** for running our internal Playwright-based scraping pipeline in the Apify environment.

## What this Actor does

- Reads an Apify Actor input payload containing a target URL.
- Runs `Scraper.deep.playwright.scrape_reviews()` using a `ScrapeConfig`.
- Writes debugging artifacts (HTML, screenshots, diagnostics) to Apify key-value store.
- Pushes the scraped reviews/comments to the Apify dataset.

## Core modules

- `apify_main.py` – Apify runtime entrypoint (reads input, runs Playwright scraper, saves debug artifacts)
- `main.py` – minimal wrapper to run `apify_main.main()`
- `cli_main.py` – local CLI runner for the same scraper (no Apify needed)

Deeper docs live in `docs/`:

- `docs/ARCHITECTURE.md`
- `docs/DEPLOYMENT.md`

## Local usage (CLI)

Using the CLI is recommended for local development and debugging.

```bash
cd Backend Development
python -m ApifyActor.cli_main \
  --url "https://example.com" \
  --platform "Generic" \
  --max-comments 100 \
  --output-json /tmp/reviews.json \
  --save-debug-html
```

Output:

- JSON array written to the `--output-json` path
- Optional `*.debug.html`, staged `*.html`, `*.png`, and diagnostics `*.json` files next to it

## Apify Cloud usage

On Apify Cloud, the entrypoint function is `ApifyActor/apify_main.py:main`.

Actor input supports these common fields:

- `pageUrl` or `url` or `startUrls[0].url`
- `platform` (defaults to `Generic`)
- `maxComments` or `maxItems` (defaults to 100)
- `scrollRounds` (defaults to 8)
- `scrollPauseMs` (defaults to 1200)

Debug artifacts are stored via `Actor.set_value()` and can be downloaded from the run's key-value store.

