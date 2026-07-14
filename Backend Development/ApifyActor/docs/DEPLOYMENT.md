# ApifyActor – Setup & Deployment Notes

This module contain *Python entrypoints* for running our internal Playwright scraper either:

- locally (via `cli_main.py`), or
- on Apify Cloud (via `apify_main.py`).

## Local run (recommended for debugging)

From the repository root (or anywhere), run the CLI:

```bash
python -m Backend\ Development.ApifyActor.cli_main \
  --url "https://example.com" \
  --platform "Generic" \
  --max-comments 100 \
  --output-json /tmp/reviews.json \
  --save-debug-html
```

If your shell has trouble with the space in `Backend Development`, instead `cd` first:

```bash
cd Backend Development
python -m ApifyActor.cli_main \
  --url "https://example.com" \
  --platform "Generic" \
  --max-comments 100 \
  --output-json /tmp/reviews.json \
  --save-debug-html
```

## Running on Apify Cloud

On Apify Cloud the entrypoint is `ApifyActor/apify_main.py` (via `ApifyActor/main.py`).

This actor expects Apify runtime environment:

- `Actor.get_input()` provides the JSON input
- `Actor.set_value()` stores debug artifacts
- `Actor.push_data()` writes the dataset output

### Debug artifacts

When scraping fails due to blocking or page load issues, the actor stores:

- HTML snapshots (`*.html`)
- screenshots (`*.png`)
- diagnostics JSON (`*.json`)

These files appear under the run's **Key-value store** in Apify Console.

## Dependencies

- `apify` (Apify Python SDK)
- `playwright`

Note: Playwright requires browser installation in the runtime image.

## Operational tips

- Use small `maxComments` and fewer scroll rounds to reduce failure surface area.
- Store debug HTML/screenshot artifacts for any failure to speed up diagnosis.

