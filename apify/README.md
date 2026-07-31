# Comment Router Apify Actor

This directory contains the Apify Cloud actor used as an optional router for
Deep Comment Analysis.

The actor receives a target URL and platform name, dispatches to a configured
downstream Apify actor, normalizes the raw output, and writes unified
comment-like records to the default Apify dataset.

## Core Modules

- `my_actor/main.py` - actor entrypoint, input validation, dispatch.
- `my_actor/fetchers.py` - platform-specific downstream actor calls.
- `my_actor/helpers.py` - run, poll, dataset, timeout, and client utilities.
- `my_actor/mappers.py` - raw output mapping to the unified comment schema.
- `my_actor/config.py` - downstream actor IDs and platform normalization.

Detailed docs:

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)
- [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md)

## Local Development

Install the Apify CLI, then run:

```bash
apify run
```

After the first run, local input is stored in:

```text
storage/key_value_stores/default/INPUT.json
```

Edit that file and rerun `apify run` to iterate.

## Required Environment Variables

This actor can call downstream actors. If it runs with limited permissions, set
one explicit token in the Apify Console actor environment:

- `DOWNSTREAM_APIFY_TOKEN` preferred.
- `ROUTER_APIFY_TOKEN` fallback name.

Never commit real tokens to this repository.

## Deployment

```bash
apify login
apify push
```

## Output Schema

The actor pushes normalized items to the default dataset. Common fields:

- `text` required.
- `author`, `timestamp`, `likes` optional.
- `sourceUrl`, `platform`, `type`.
- `source_comment_id`, `parent_comment_id`, `reply_depth` when available.

## Third-Party Dependency Note

The router is configured to call third-party Apify Store actors. Availability,
pricing, and terms for those actors are controlled by their maintainers, not by
this repository.
