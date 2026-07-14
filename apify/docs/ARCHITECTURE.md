# Comment Router Actor – Architecture


It acts as a **router + normalizer**:

1. It receives a small JSON input describing **what to scrape** (platform hint, URL, maxComments).
2. It dispatches to a platform-specific fetcher.
3. Each fetcher calls a **downstream Apify Actor** (often a third-party scraper) and retrieves dataset items.
4. Raw items are mapped into a **unified comment schema**.
5. The Actor pushes normalized comments to the default dataset.

## Main modules

- `my_actor/main.py`
  - Actor entrypoint.
  - Sanitizes stale task-default fields (Apify Tasks merge saved defaults with run overrides).
  - Selects the platform fetcher and pushes normalized items.

- `my_actor/fetchers.py`
  - One fetcher per platform.
  - Builds the downstream actor input shape.
  - Enforces `max_comments` and logs counts.

- `my_actor/helpers.py`
  - Low-level helper utilities.
  - `call_actor_and_get_items()` starts a downstream run, polls for completion, and fetches items from the dataset.
  - Enforces a wall-clock timeout (`DOWNSTREAM_HARD_TIMEOUT_SECONDS`) to avoid runaway runs.

- `my_actor/mappers.py`
  - Converts platform-specific raw fields into a consistent comment item shape.

- `my_actor/config.py`
  - Actor IDs per platform.
  - Platform normalization and host-allowlists used to detect stale/mismatched inputs.

## Data contract (what this Actor outputs)

Each pushed dataset item is a dict with the common fields (platforms may omit some fields):

- `text` (string, required)
- `author` (string | null)
- `timestamp` (string | null)
- `likes` (int)
- `title` (string | null)
- `sourceUrl` (string | null)
- `platform` (string)
- `type` ("comment" | "reply" | ...)
- `source_comment_id` (string | null)
- `parent_comment_id` (string | null)
- `reply_depth` (int)
