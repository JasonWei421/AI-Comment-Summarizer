# Development History

This document keeps the project history out of the main README while preserving
the engineering evolution that is useful for reviewers.

The project was built as a team capstone project. Items marked incomplete were
not claimed as delivered project capability.

## Milestones

### Real Data Integration

- Connected the Chrome extension to the active browser tab URL.
- Sent the live page URL and captured comment HTML to the backend.
- Added multi-stage loading messages in the extension UI.
- Built the first Python scraping path for real comment data.
- Added Playwright-based scraping for pages that require browser rendering.
- Added comment cleaning for HTML, emoji-heavy text, short stubs, and UI noise.
- Started prompt testing on real public comment corpora.

### Multi-Agent Analysis And Visualization

- Added frontend sentiment and behavior visualization.
- Moved comment-ranking signal calculation closer to the extension workflow.
- Split LLM responsibilities into summary, topic/sentiment, context/profile, and
  aggregation components.
- Added async threadpool execution in the FastAPI backend to avoid blocking the
  API event loop during scraper and LLM work.

### Two-Stage Analysis And Cancellation

- Introduced Basic Analysis as a fast path using visible page DOM.
- Introduced Deep Comment Analysis as a richer backend scraping path.
- Added the request contract fields `mode`, `fetch_comments`, `comment_limit`,
  and backend `task_id`.
- Added cancel support across frontend and backend using cooperative cancellation
  events.
- Added in-memory caching for analysis results and per-URL basic comments.
- Hardened scraper behavior for pagination, early stop, anti-bot failures, and
  dynamic comment loading.
- Added structured LLM output with Pydantic schemas.

### Deep Scraper Maturation

- Added map-reduce chunking for long comment sets.
- Combined basic-mode seed comments with deep-mode scraping results.
- Added local Playwright strategies and embedded review-platform adapters.
- Added optional Apify-assisted fallback and specialized router integration.
- Added behavior profile dimensions used by the extension result UI:
  participation, expertise, constructiveness, consensus, and freshness.

### Beta Testing And Bug Fixing

- Added verification modules for empty pages, restricted pages, dynamic loading,
  promoted content filtering, and platform-specific parsing edge cases.
- Added on-demand frontend chart loading to reduce bundle weight.
- Added source attribution through representative "golden comments".
- Cloud deployment of the FastAPI backend was tracked but not completed in this
  repository.

### Ranking And Anchored Summarization

- Unified the ranking formula with a temporal confidence weight.
- Split selected comments into high-importance and secondary groups before LLM
  prompting.
- Added weighted headline sentiment for the popup summary.
- Refined the popup layout around summary-first reading.

### Extension Reliability And UX

- Added a settings drawer and per-platform auto-start preferences.
- Added header controls for clearing state and opening settings.
- Improved popup sizing across loading, error, cancelled, and result states.
- Made cancellation more robust when the MV3 service worker is restarted.
- Added URL normalization for equivalent runs, including review-tab cases.
- Added scraper early-stop logic for no-growth scrolling and sponsored-label
  filtering for load-more actions.

### Final Delivery Status

- Final report and demo video were tracked as external course deliverables but
  are not included in this repository.
- A production cloud deployment is not included here. Local execution remains
  the documented supported path.
