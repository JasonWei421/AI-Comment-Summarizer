# Comment Router (Apify Cloud Actor)

This is the **Apify Actor** that runs on **Apify Cloud** (or locally via `apify run`).

The Actor is a **router + normalizer** for comment/review scraping:

1. It receives a JSON input like `{ platform, url/pageUrl, maxComments }`.
2. It selects a platform-specific fetcher (YouTube/Reddit/Amazon/…)
3. The fetcher calls a *downstream Apify Actor* (often a third-party scraper).
4. Raw output is mapped to a **unified comment schema**.
5. The Actor writes normalized items to the default Apify dataset.

## Core modules

- `my_actor/main.py` – entrypoint, input sanitization, dispatch to fetchers
- `my_actor/fetchers.py` – platform-specific downstream actor calls
- `my_actor/helpers.py` – run/poll/fetch dataset utilities + timeouts
- `my_actor/mappers.py` – field mapping to the unified schema
- `my_actor/config.py` – downstream actor IDs + platform normalization

Deeper detail documents are in `docs/`:

- `docs/ARCHITECTURE.md`
- `docs/DEPLOYMENT.md`

## Local development

Install Apify CLI and run locally:

```bash
brew install apify-cli
apify run
```

After the first run, local input is stored in:

- `storage/key_value_stores/default/INPUT.json`

Edit that file and re-run `apify run` to iterate.

## Required environment variables (Cloud)

This Actor can call *other* Actors. If it runs with limited permissions, it needs an explicit token to start downstream actors.

Set **one** of these in Apify Console (Actor → Settings → Environment variables):

- `DOWNSTREAM_APIFY_TOKEN` (preferred)
- `ROUTER_APIFY_TOKEN` (fallback name)

## Deployment

```bash
apify login
apify push
```

## Output schema

The Actor pushes a list of normalized comment-like dicts to the default dataset.

Common fields:

- `text` (required)
- `author` (optional)
- `timestamp` (optional)
- `likes` (optional)
- `sourceUrl`, `platform`, `type`
- `source_comment_id`, `parent_comment_id`, `reply_depth` (when available)
