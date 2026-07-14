# Scraper Module Overview

## Purpose

`Scraper/` is the backend comment collection layer used by `main.py`.
It provides:

- `scrape_comments_normal(...)`: basic/normal mode, using frontend-provided `raw_html`
- `scrape_comments_deep(...)`: deep mode, using backend-side fetching or Playwright
- `inspect_page_comment_readiness(...)`: preflight check for whether the page has enough visible comments

The design goal is:

- keep `main.py` importing only from `generic_scraper.py`
- separate platform-specific parsing from shared utilities
- keep normal/basic parsing modular and easy to extend
- allow deep logic to evolve independently

## Current Structure

```text
Scraper/
+-- generic_scraper.py
+-- README.md
+-- __init__.py
+-- config/
|   +-- platform_config.py
|   +-- scraper_models.py
|   +-- integration_settings.py
|   +-- __init__.py
+-- utils/
|   +-- scraper_utils.py
|   +-- smart_detect.py
|   +-- comment_cleaner.py
|   +-- pw_utils.py
|   +-- __init__.py
+-- normal/
|   +-- scraper_normal.py
|   +-- __init__.py
|   +-- detection/
|   |   +-- page_types.py
|   |   +-- __init__.py
|   +-- shared/
|   |   +-- common.py
|   |   +-- __init__.py
|   +-- platforms/
|   |   +-- youtube_normal.py
|   |   +-- reddit_normal.py
|   |   +-- bilibili_normal.py
|   |   +-- google_reviews_normal.py
|   |   +-- amazon_reviews_normal.py
|   |   +-- bestbuy_reviews_normal.py
|   |   +-- booking_reviews_normal.py
|   |   +-- agoda_reviews_normal.py
|   |   +-- x_normal.py
|   |   +-- tiktok_normal.py
|   |   +-- linkedin_normal.py
|   |   +-- social_comments_normal.py
|   |   +-- __init__.py
|   +-- generic/
|       +-- generic_normal.py
|       +-- generic_common.py
|       +-- generic_selector.py
|       +-- generic_structured.py
|       +-- generic_template.py
|       +-- generic_engagement.py
|       +-- __init__.py
+-- deep/
    +-- scraper_deep.py
    +-- adaptive.py
    +-- comment_cache.py
    +-- __init__.py
    +-- apify/
    |   +-- __init__.py
    |   +-- router.py
    |   +-- client.py
    |   +-- normalizer.py
    |   +-- assist.py
    +-- platforms/
    |   +-- bazaarvoice_api.py
    |   +-- powerreviews_api.py
    |   +-- trustpilot_api.py
    |   +-- yotpo_api.py
    |   +-- bilibili.py
    |   +-- __init__.py
    +-- playwright/
        +-- __init__.py
        +-- generic.py
        +-- generic_expansion.py
        +-- youtube.py
        +-- bazaarvoice.py
        +-- density.py
        +-- core.py
        +-- exceptions.py
```

## Public Entry Flow

```text
main.py
  +-- Scraper/generic_scraper.py
        +-- scrape_comments_normal(...)
        |     +-- normal/scraper_normal.py
        |           +-- normal/detection/page_types.py
        |           +-- platform + page_type dispatch
        |                 +-- YouTube         -> normal/platforms/youtube_normal.py
        |                 +-- Reddit          -> normal/platforms/reddit_normal.py
        |                 +-- Bilibili        -> normal/platforms/bilibili_normal.py
        |                 +-- TikTok          -> normal/platforms/tiktok_normal.py
        |                 +-- LinkedIn        -> normal/platforms/linkedin_normal.py
        |                 +-- X               -> normal/platforms/x_normal.py
        |                 +-- GoogleReviews   -> normal/platforms/google_reviews_normal.py
        |                 +-- AmazonReviews   -> normal/platforms/amazon_reviews_normal.py
        |                 +-- BestBuy         -> normal/platforms/bestbuy_reviews_normal.py
        |                 +-- BookingReviews  -> normal/platforms/booking_reviews_normal.py
        |                 +-- AgodaReviews    -> normal/platforms/agoda_reviews_normal.py
        |                 +-- Facebook/Insta. -> normal/platforms/social_comments_normal.py
        |                 +-- Generic         -> normal/generic/generic_normal.py
        |
        +-- scrape_comments_deep(...)
        |     +-- deep/scraper_deep.py
        |           +-- specialized API adapters (direct fetch, no browser):
        |           |     +-- deep/platforms/bazaarvoice_api.py
        |           |     +-- deep/platforms/powerreviews_api.py
        |           |     +-- deep/platforms/trustpilot_api.py
        |           |     +-- deep/platforms/yotpo_api.py
        |           |     +-- deep/platforms/bilibili.py
        |           +-- adaptive network-interception strategy:
        |           |     +-- deep/adaptive.py  (XHR sniffing + DOM probes)
        |           +-- playwright fallback:
        |           |     +-- deep/playwright/youtube.py
        |           |     +-- deep/playwright/bazaarvoice.py
        |           |     +-- deep/playwright/generic.py
        |           |           + generic_expansion.py  (load-more clicks, no-progress early stop)
        |           |           + density.py            (density-based candidate clustering)
        |           +-- specialized Apify routing:
        |           |     +-- deep/apify/router.py
        |           |     +-- deep/apify/client.py
        |           |     +-- deep/apify/normalizer.py
        |           +-- legacy Apify assist (low-count fallback):
        |                 +-- deep/apify/assist.py
        |
        +-- inspect_page_comment_readiness(...)
```

## Supported Platforms

### Explicitly supported in normal/basic mode

- `YouTube`
- `Reddit`
- `Bilibili`
- `X`
- `TikTok`
- `LinkedIn`
- `GoogleReviews`
- `AmazonReviews`
- `BestBuy`
- `BookingReviews`
- `AgodaReviews`
- `FacebookComments` (via `social_comments_normal`)
- `InstagramComments` (via `social_comments_normal`)
- `Generic`

These are detected in [scraper_utils.py](</D:/Capstone-CS6/5703-cs6-3/Backend Development/Scraper/utils/scraper_utils.py:1>) (`detect_platform`), refined by [page_types.py](</D:/Capstone-CS6/5703-cs6-3/Backend Development/Scraper/normal/detection/page_types.py:1>), and dispatched in [scraper_normal.py](</D:/Capstone-CS6/5703-cs6-3/Backend Development/Scraper/normal/scraper_normal.py:1>).

### Platform detection rules

- `reddit.com` -> `Reddit`
- `youtube.com` / `youtu.be` -> `YouTube`
- `x.com` / `twitter.com` -> `X`
- `tiktok.com` -> `TikTok`
- `linkedin.com` -> `LinkedIn`
- `bilibili.com` / `b23.tv` -> `Bilibili`
- `google.*` maps/review URLs -> `GoogleReviews`
- `amazon.*` / `amzn.to` -> `AmazonReviews`
- `bestbuy.com` -> `BestBuy`
- `booking.com` -> `BookingReviews`
- `agoda.com` -> `AgodaReviews`
- `facebook.com` -> `FacebookComments`
- `instagram.com` -> `InstagramComments`
- everything else -> `Generic`

### Page-type detection inside supported platforms

Normal/basic mode now uses:

- `platform detection` from URL
- `page type detection` from URL + current DOM
- `platform + page_type` dispatch

Current page-type examples:

- `YouTube`
  - `video_initial_data`
  - `video_comment_threads`
  - `video_watch_page`
- `Reddit`
  - `shreddit_thread`
  - `legacy_dom_thread`
  - `post_page`
  - `comment_thread`
- `Bilibili`
  - `comment_web_component`
  - `legacy_reply_list`
  - `dynamic_or_article`
  - `video_page`
- `GoogleReviews`
  - `maps_review_panel`
  - `maps_place_page`
  - `review_lookup_page`
- `X`
  - `status_thread`
  - `status_page`
  - `timeline_feed`
- `AmazonReviews`
  - `review_list_page`
  - `product_page_with_review_summary`
  - `product_page`
- `Generic`
  - `structured_review_page`
  - `testid_review_page`
  - `selector_review_page`
  - `review_widget_page`
  - `generic_page`

## Normal vs Deep

| Aspect | Normal / Basic | Deep |
|---|---|---|
| Input source | frontend `raw_html` | backend HTTP fetch / Playwright |
| Speed | fast | slower |
| Coverage | depends on what is visible in page DOM | usually broader |
| Best use case | quick page analysis after user scrolls to comments | pages that need automatic scrolling/loading |
| Main code path | `normal/` with `platform + page_type` dispatch | `deep/` |

## Normal Module Breakdown

### `normal/scraper_normal.py`

Dispatcher layer for normal/basic mode.

Responsibilities:

- detect platform
- detect page type
- route to the correct parser strategy for `platform + page_type`
- attach `metadata.page_type` to normal-mode outputs
- keep external API stable

### `normal/detection/page_types.py`

Page-type detection for known platforms.

Responsibilities:

- inspect URL + DOM shape
- distinguish templates under the same host
- let normal/basic mode branch by page shape instead of only broad selectors

### `normal/shared/common.py`

Shared helpers for normal-mode modules.

Responsibilities:

- simple selector text helpers
- lightweight shared constants

### `normal/platforms/youtube_normal.py`

YouTube basic parsing.

Responsibilities:

- parse `ytInitialData`
- walk nested JSON comments
- fallback to DOM comment extraction
- support multiple YouTube page types through dispatcher strategy

### `normal/platforms/reddit_normal.py`

Reddit basic parsing.

Responsibilities:

- JSON API parsing helper
- DOM parsing for visible Reddit comments
- promoted content filtering
- score/upvote extraction
- merge DOM and JSON depending on page type

### `normal/platforms/bilibili_normal.py`

Bilibili basic parsing.

Responsibilities:

- parse legacy reply lists and new web-component comment DOM
- extract text/author/time/likes
- filter CSS and activity noise
- strip concatenated footer/UI text from comment bodies

### `normal/platforms/google_reviews_normal.py`

Google Reviews basic parsing.

Responsibilities:

- parse Google Maps review panels and related visible review cards
- extract review text, author, timestamp
- extract rating when present
- extract helpful count when present

### `normal/platforms/amazon_reviews_normal.py`

Amazon review parsing.

Responsibilities:

- parse review blocks from Amazon review pages
- distinguish product pages from dedicated review-list pages
- extract body, author, timestamp
- parse helpful-vote text
- parse star rating

### `normal/generic/generic_normal.py`

Generic fallback parser for broad websites.

Responsibilities:

- orchestrate the generic extraction pipeline
- merge selector / structured / template results
- apply smart-detect only when weaker paths need help
- dedupe and trim before returning comment candidates
- fallback path for known platforms when a page type does not match dedicated DOM assumptions

### `normal/generic/generic_common.py`

Shared generic heuristics and metadata extraction.

Responsibilities:

- generic author / timestamp / body extraction
- shared review-root discovery
- anti-noise / anti-overlay heuristics
- generic scoring helpers

### `normal/generic/generic_selector.py`

Selector and root-promotion path for generic pages.

Responsibilities:

- selector-based extraction
- comment-root promotion
- per-root scoring and acceptance / rejection diagnostics
- review-card preference for widget-style review DOMs

### `normal/generic/generic_structured.py`

Structured review/comment extraction for generic pages.

Responsibilities:

- structured data extraction from JSON-LD / microdata / HTML
- fallback parsing of embedded structured review markup

### `normal/generic/generic_template.py`

Repeated-group template extraction for generic pages.

Responsibilities:

- repeated container/group analysis
- template-based comment discovery
- template-side anti-noise filtering

### `normal/generic/generic_engagement.py`

Engagement extraction helpers for generic pages.

Responsibilities:

- generic engagement extraction
- compact-number parsing for likes / votes / reactions

## Shared Utility Modules

### `utils/scraper_utils.py`

Shared low-level utilities.

Responsibilities:

- text cleanup
- timestamp normalization
- compact number parsing
- platform detection
- deduplication
- ranking
- payload conversion helpers

### `utils/smart_detect.py`

Fallback detection for comment-like structures when fixed selectors are weak.

Main ideas:

- semantic search by class/id patterns
- repeated structure detection
- best-text extraction from nested containers
- scoring candidate groups to avoid cards/sidebar/recommendation blocks

### `utils/comment_cleaner.py`

Comment cleanup before sending data into the LLM layer.

Responsibilities:

- strip ads and UI text
- score comment quality
- keep the most usable subset for analysis

### `utils/pw_utils.py`

Shared Playwright helpers for deep mode.

Responsibilities:

- dismiss consent dialogs
- anti-bot checks
- DOM extraction helpers
- reply expansion helpers

## Deep Module Notes

Deep logic is intentionally separate from the normal/basic layer. The
deep pipeline now ships four orthogonal strategies and `scraper_deep.py`
picks per-URL:

1. **Specialised API adapters** (no browser at all) under
   `deep/platforms/` — fastest path, used when a vendor exposes a stable
   review API:
   - `bazaarvoice_api.py` — BV widget on BestBuy, JB Hi-Fi, …
   - `powerreviews_api.py` — PowerReviews widget
   - `trustpilot_api.py` — Trustpilot reviews
   - `yotpo_api.py` — Yotpo reviews
   - `bilibili.py` — Bilibili comment JSON API
2. **Adaptive network interception** (`deep/adaptive.py`) — opens a
   headless Chromium, listens for XHR responses matching the platform's
   comment-fetch pattern, and falls back to DOM probes every 4 scrolls.
   Has a no-growth early stop so XHR-dry pages don't burn the full
   round budget.
3. **Playwright fallback** under `deep/playwright/`:
   - `youtube.py` — YouTube-specific Phase 1 / Phase 2 scrolling.
   - `bazaarvoice.py` — Playwright path for BV pages when the API
     adapter can't reach the data.
   - `generic.py` + `generic_expansion.py` — generic scroll + load-more
     click expansion (with sponsored-label filter), plus
     `density.py` density-based candidate clustering when selectors
     fail.
4. **Specialised Apify routing** (`deep/apify/router.py` +
   `client.py` + `normalizer.py`) — managed cloud scraping for
   mainstream sites (Amazon, Booking, BestBuy when API + Playwright
   are blocked / saturated). Falls back to the local strategies on
   failure.

Per-platform current behaviour:

- `YouTube`: Playwright (`playwright/youtube.py`) — phase-1 scroll to
  the comments section, phase-2 paginated extraction with no-growth
  stop.
- `Reddit`: prefer frontend `raw_html`, otherwise JSON API.
- `Bilibili`: `deep/platforms/bilibili.py` JSON API.
- `Amazon` / `Booking` / `BestBuy`: specialised Apify task via
  `deep/apify/router.py`, falls back to API adapters or Playwright.
- `BV-powered sites` (e.g. JB Hi-Fi): `deep/platforms/bazaarvoice_api.py`
  → `deep/playwright/bazaarvoice.py` → generic Playwright.
- `Generic`: adaptive network-interception → generic Playwright with
  `generic_expansion` + `density` fallback.
- All deep platforms can optionally invoke `deep/apify/assist.py` when
  the primary strategy returns fewer than `APIFY_ASSIST_TRIGGER_COUNT`
  comments.

### Deep Apify Specialized Routing

The deep pipeline now supports an optional specialized-routing path for mainstream sites.

Routing behavior:

- deep mode first checks URL/domain routing rules in `deep/apify/router.py`
- when a route is matched, the backend calls a single cloud router task via `deep/apify/client.py`
- the router task is expected to return dataset items that are normalized by `deep/apify/normalizer.py`
- if the router task fails or returns no usable items, the backend falls back to the existing local deep scraper

Main implementation files:

- [scraper_deep.py](</D:/Capstone-CS6/5703-cs6-3/Backend Development/Scraper/deep/scraper_deep.py:1>)
- [router.py](</D:/Capstone-CS6/5703-cs6-3/Backend Development/Scraper/deep/apify/router.py:1>)
- [client.py](</D:/Capstone-CS6/5703-cs6-3/Backend Development/Scraper/deep/apify/client.py:1>)
- [normalizer.py](</D:/Capstone-CS6/5703-cs6-3/Backend Development/Scraper/deep/apify/normalizer.py:1>)

### Deep Apify Assist

The deep pipeline now supports an optional Apify-assisted fallback path.

Trigger behavior:

- deep scraping first uses the normal platform-specific strategy
- if the collected comment count is below `APIFY_ASSIST_TRIGGER_COUNT` (default `100`)
- and Apify is enabled and configured
- the backend calls Apify to pull additional comments/reviews and merges them with the primary results

Main implementation files:

- [scraper_deep.py](</D:/Capstone-CS6/5703-cs6-3/Backend Development/Scraper/deep/scraper_deep.py:1>)
- [assist.py](</D:/Capstone-CS6/5703-cs6-3/Backend Development/Scraper/deep/apify/assist.py:1>)
- [integration_settings.py](</D:/Capstone-CS6/5703-cs6-3/Backend Development/Scraper/config/integration_settings.py:1>)

Debug logs added for troubleshooting:

- `[DEEP DEBUG][start|primary_done|apify_assist_done|finalize]`
- `[DEEP DEBUG][youtube_*|reddit_*|generic_*]`
- `[APIFY DEBUG][request_start|response_received|response_error|normalize_done|skip_*]`

Recommended environment variables:

- `APIFY_ENABLED=true`
- `APIFY_API_TOKEN=...`
- `APIFY_TASK_ROUTER=...`
- `APIFY_COMMENT_TASK_ID=...`
  or `APIFY_COMMENT_ACTOR_ID=...`
- `APIFY_ASSIST_TRIGGER_COUNT=100`
- `APIFY_TIMEOUT_SECONDS=180`
- `APIFY_DATASET_LIMIT=200`
- `APIFY_MEMORY_MBYTES=...` optional
- `APIFY_BUILD=...` optional
- `APIFY_USE_CLEAN_DATASET=true`

Notes:

- `APIFY_API_TOKEN` is now the single token variable used by both specialized routing and legacy Apify assist
- `APIFY_TOKEN` is still accepted as a backward-compatible alias, but it does not need to be duplicated in `.env`

## Readiness Inspection

`inspect_page_comment_readiness(...)` lives in `generic_scraper.py`.

It checks whether the current page DOM has enough visible comments for basic analysis and returns:

- detected platform
- detected page type
- loaded comment count
- recommended action
- a user-facing message

Readiness inspection now follows the same `platform + page_type` branching idea as
the actual normal/basic scraper, so preflight behavior and final scraping are
based on the same template assumptions.

This is used to warn users when they need to:

- scroll more
- expand replies
- switch to deep mode

## Why Explicit Platform Modules Matter

Moving Google Reviews and Amazon Reviews into dedicated normal modules makes support clearer because:

- the supported platforms are visible in code and documentation
- platform-specific selectors are easier to maintain
- bugs can be fixed without destabilizing the generic fallback
- the project can more confidently claim explicit support instead of saying "generic may work"

## Key Files

| File | Role |
|---|---|
| `generic_scraper.py` | unified backend-facing scraper entry |
| `config/platform_config.py` | platform selector and scrolling config |
| `config/scraper_models.py` | shared models and constants |
| `config/integration_settings.py` | scraper-side integration and Apify settings |
| `utils/scraper_utils.py` | shared parsing and normalization helpers |
| `utils/smart_detect.py` | generic fallback detection |
| `normal/scraper_normal.py` | normal-mode dispatcher |
| `normal/detection/page_types.py` | page-type detection for known platforms |
| `normal/shared/common.py` | shared normal-mode helper utilities |
| `normal/platforms/google_reviews_normal.py` | Google Reviews parser |
| `normal/platforms/amazon_reviews_normal.py` | Amazon Reviews parser |
| `normal/platforms/reddit_normal.py` | Reddit parser |
| `normal/platforms/youtube_normal.py` | YouTube parser |
| `normal/platforms/x_normal.py` | X parser |
| `normal/platforms/bilibili_normal.py` | Bilibili parser |
| `normal/generic/generic_normal.py` | generic fallback orchestrator |
| `normal/generic/generic_selector.py` | generic selector extraction |
| `normal/generic/generic_structured.py` | generic structured-data extraction |
| `normal/generic/generic_template.py` | generic repeated-group extraction |
| `normal/generic/generic_common.py` | generic shared heuristics |
| `normal/generic/generic_engagement.py` | generic engagement parsing |
| `deep/scraper_deep.py` | deep-mode dispatcher |
| `deep/apify/assist.py` | Apify-assisted deep fallback and dataset normalization |
| `deep/apify/router.py` | URL-to-specialized-route matching |
| `deep/apify/client.py` | single-router-task Apify invocation |
| `deep/apify/normalizer.py` | specialized Apify result flattening and normalization |
| `deep/playwright/generic.py` | generic Playwright deep adapter |
| `deep/playwright/youtube.py` | YouTube Playwright deep scraper |
| `deep/playwright/core.py` | shared review-page Playwright core |

## Extending to a New Platform

If you want to add a new explicit platform such as `StackOverflow` or `X/Twitter`, the recommended process is:

1. Add platform detection in `utils/scraper_utils.py`
2. Add page-type detection rules in `normal/detection/page_types.py`
3. Add selector config in `config/platform_config.py` if needed
4. Create a dedicated parser in `normal/platforms/`
5. Route the new platform in `normal/scraper_normal.py`
6. Add readiness logic in `generic_scraper.py`
7. Map the platform to the correct `CommentSource` in `main.py`
8. Only if needed, add a dedicated deep strategy later

This keeps the normal/basic layer modular and makes supported-platform claims explicit at both the platform level and the page-template level.

## Verification Modules

Scraper-related verification code is maintained in the backend-wide
`verification/` package instead of a local `tests/` folder.

```text
Backend Development/verification/scraper/
+-- bestbuy_fast_fallback.py
+-- bilibili_text_truncation.py
+-- booking_basic_extraction.py
+-- comment_cleaner_ui_cta.py
+-- content_noise_primitives.py
+-- deep_analysis_cancellation.py
+-- deep_analysis_uses_basic_comments.py
+-- deep_comment_cache.py
+-- extreme_scenarios.py
+-- linkedin_apify_platform.py
+-- linkedin_feed_focused_post.py
+-- linkedin_feed_url_synthesis.py
+-- linkedin_normal_parser.py
+-- linkedin_obfuscated_feed.py
+-- non_analyzable_aggregator_gate.py
+-- tiktok_text_truncation.py
+-- twitter_comments_apify_platform.py
+-- x_discover_more_boundary.py
+-- x_promoted_tweet_filter.py
+-- youtube_basic_likes.py
```

These modules verify (selection):

- basic comment reuse inside deep analysis
- deep-analysis cancellation while waiting on specialised Apify routes
- LinkedIn obfuscated feed parsing + Apify platform integration
- Twitter / X promoted-tweet filtering and Apify platform integration
- BestBuy structured-only fast fallback (skips slow generic template path)
- Booking / TikTok / Bilibili / YouTube basic-mode extraction edge cases
- Generic noise / UI-CTA cleaner correctness
- Extreme-scenario handling (empty pages, blocked pages, …)

Run scraper verification modules with:

```bash
cd "Backend Development"
# Run a specific module:
..\venv\Scripts\python.exe -m unittest \
  verification.scraper.deep_analysis_uses_basic_comments \
  verification.scraper.deep_analysis_cancellation

# Or auto-discover everything under verification/scraper/:
..\venv\Scripts\python.exe -m unittest discover -s verification/scraper -p "*.py"
```
