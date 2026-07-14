# Comment Router Actor – Setup, Local Run, Deployment

This is an Apify Actor. It can be run as locally for development, or deployed to Apify Cloud.

## Prerequisites

- Python (Apify uses the Docker image, but local dev benefits from a local Python too)
- Apify CLI

```bash
brew install apify-cli
apify --version
```

## Configure secrets / environment

This Actor may need to call **other Actors** (often third-party scrapers). Depending on how your Actor is configured on Apify, it may run with limited permissions.

If it has failures when starting downstream actors, set one of these environment variables in Apify Console (Actor → Settings → Environment variables):

- `DOWNSTREAM_APIFY_TOKEN` (recommended)
- `ROUTER_APIFY_TOKEN` (fallback name)

These tokens must have permission to run the downstream Actors you reference in `my_actor/config.py`.

## Local development

From `Backend Development/apify/`:

```bash
# Install deps into the local actor environment
apify run
```

To change inputs locally, edit `storage/key_value_stores/default/INPUT.json` (created after the first run) or pass input via Apify CLI.

## Deploy to Apify Cloud

```bash
apify login
apify push
```

After pushing, run in Apify Console or via API.

## Troubleshooting

### “Returned instantly with 0 items”
Often caused by stale task defaults (e.g., `routeMatcher` or `pageUrl` from another platform). The router logs a warning when it strips stale fields.

### Downstream runs time out
The router enforces `DOWNSTREAM_HARD_TIMEOUT_SECONDS` (see `my_actor/config.py`). If the downstream actor cannot finish in time, you may get partial results or a router-level timeout sentinel depending on platform.

