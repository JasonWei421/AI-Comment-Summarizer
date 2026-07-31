# AI Comment Summarizer

AI Comment Summarizer is a team capstone project that summarizes public
comment sections from a Chrome extension. The extension collects comments from
the active page, sends them to a FastAPI backend, and returns an
opinion-balanced summary grounded in representative comments rather than only
the most-liked replies.

This repository presents the complete team project. Individual contribution
details should be added by the repository owner before using it as a personal
portfolio item.

## What It Does

- Runs as a Chrome Manifest V3 popup extension.
- Detects supported comment/review pages and can start analysis from the
  active browser tab.
- Provides a fast Basic Analysis path from visible page HTML.
- Provides a Deep Comment Analysis path that can use backend-side Playwright
  scraping and optional Apify cloud routing.
- Ranks comments before LLM summarization so the summary is anchored on
  representative, high-signal comments.
- Returns summary, sentiment, themes, context notes, behavioral profile signals,
  and representative comments.
- Supports cancellation and per-URL caching for long-running analysis.

## Current Platform Support

Support varies by layer. The project should not be read as claiming identical
coverage on every platform.

Basic mode has explicit parsers or platform-aware handling for:

- YouTube
- Reddit
- Bilibili
- X / Twitter
- TikTok
- LinkedIn
- Google Maps reviews
- Amazon reviews
- BestBuy reviews
- Booking.com reviews
- Agoda reviews
- Facebook comments
- Instagram comments
- Generic review/comment pages

The extension's current auto-start settings UI lists a smaller adapted set:
YouTube, Reddit, Bilibili, Google Maps reviews, X / Twitter, Amazon reviews,
and Booking.com reviews.

Deep mode can combine local Playwright strategies, embedded review API
adapters, and optional Apify routing. Apify-backed platforms require a configured
Apify token and router task; otherwise deep mode falls back to local scraping
where possible.

## Technical Highlights

- **Two-stage analysis:** Basic mode prioritizes speed using visible DOM;
  Deep mode expands coverage with backend scraping and richer LLM analysis.
- **Anchored summarization:** comments are scored before prompting, then split
  into high-importance and secondary groups so the LLM is grounded in
  representative evidence.
- **Multi-agent backend pipeline:** separate agents handle basic summary,
  topic/sentiment, context/profile, aggregation, chunking, retries, and provider
  selection.
- **Scraper architecture:** platform-specific parsers are separated from shared
  cleaning, deduplication, page-readiness, Playwright, and Apify integration
  utilities.
- **Resilience features:** cooperative cancellation, in-memory analysis cache,
  basic-comment cache, scraper fallbacks, token masking in Apify error paths,
  and verification modules for known edge cases.

## Repository Layout

```text
.
+-- Browser extension Dev/
|   +-- extension-ui/              # Vue 3 + Vite Chrome MV3 extension
|       +-- public/                # manifest, service worker, content scripts
|       +-- src/                   # popup UI and components
|       +-- package.json
|       +-- .env.example
+-- Backend Development/
|   +-- main.py                    # FastAPI entrypoint
|   +-- Scraper/                   # basic/deep comment collection layer
|   +-- Model/                     # LLM agents and schemas
|   +-- ApifyActor/                # Apify runtime wrapper for internal scraper
|   +-- prompt_eval/               # prompt evaluation harness
|   +-- verification/              # unittest-based backend/scraper/model checks
|   +-- requirements.txt
|   +-- requirements-eval.txt
|   +-- .env.example
+-- apify/                         # Apify cloud comment-router actor
+-- docs/
|   +-- DEVELOPMENT_HISTORY.md
|   +-- VERIFICATION.md
+-- .gitignore
```

Detailed subsystem docs:

- [Extension UI](Browser%20extension%20Dev/extension-ui/README.md)
- [Scraper architecture](Backend%20Development/Scraper/README.md)
- [Model architecture](Backend%20Development/Model/README.md)
- [Backend Apify actor](Backend%20Development/ApifyActor/README.md)
- [Apify router actor](apify/README.md)
- [Development history](docs/DEVELOPMENT_HISTORY.md)
- [Verification guide](docs/VERIFICATION.md)

## Tech Stack

- **Frontend:** Vue 3, Vite, Chrome Manifest V3 extension APIs.
- **Backend API:** Python, FastAPI, Uvicorn, Pydantic.
- **Scraping:** BeautifulSoup, requests, Playwright Chromium, platform-specific
  parsers, optional Apify cloud actor routing.
- **LLM layer:** LangChain Core, Gemini via `langchain-google-genai`, Qwen via
  DashScope's OpenAI-compatible endpoint.
- **Evaluation:** `unittest` verification modules, optional ROUGE/BERTScore
  prompt evaluation harness.

## Local Setup

### 1. Backend

Use Python 3.12 or a compatible modern Python 3 version.

```bash
cd "Backend Development"
python -m venv .venv
.venv\Scripts\activate
python -m pip install -r requirements.txt
python -m playwright install chromium
copy .env.example .env
```

Edit `Backend Development/.env` and set one LLM provider key:

```env
LLM_PROVIDER=qwen
DASHSCOPE_API_KEY=your_dashscope_key_here
```

or:

```env
LLM_PROVIDER=gemini
GOOGLE_API_KEY=your_google_api_key_here
```

Apify is optional for local development. Keep `APIFY_ENABLED=false` unless you
have a router actor and token configured.

Start the backend:

```bash
cd "Backend Development"
.venv\Scripts\activate
python -m uvicorn main:app --reload
```

The API listens at `http://127.0.0.1:8000`.

### 2. Chrome Extension

```bash
cd "Browser extension Dev/extension-ui"
npm install
npm run build
```

Load the built extension:

1. Open `chrome://extensions/`.
2. Enable Developer mode.
3. Click **Load unpacked**.
4. Select `Browser extension Dev/extension-ui/dist`.

Local builds default to `http://localhost:8000` for the backend. To build
against another backend host, set `VITE_BACKEND_BASE_URL` in
`Browser extension Dev/extension-ui/.env` before running `npm run build`.

## API Overview

The extension uses these backend endpoints:

- `GET /` - health check.
- `GET /api/platform-profile?page_url=...` - platform and routing preflight.
- `POST /api/analyze` - runs Basic or Deep analysis.
- `POST /api/cancel` - cancels an in-flight analysis task.

Example Basic Analysis request:

```bash
curl -sS -X POST http://127.0.0.1:8000/api/analyze \
  -H "Content-Type: application/json" \
  -d "{\"page_url\":\"https://www.youtube.com/watch?v=KDorKy-13ak\",\"mode\":\"basic\",\"raw_html\":\"<html>...</html>\"}"
```

`raw_html` is required for Basic mode because it parses the page DOM captured by
the extension. Deep mode can use `raw_html` as a seed but may also fetch comments
from the backend.

## Testing And Verification

Run the core verification suite from `Backend Development`:

```bash
python -m unittest discover -s verification -p "*.py"
```

Some verification modules touch scraper, Playwright, or LLM-adjacent behavior
and may require installed browsers or provider credentials. See
[docs/VERIFICATION.md](docs/VERIFICATION.md) for the module layout, focused
commands, and known manual checks.

Prompt evaluation lives under `Backend Development/prompt_eval/` and can compare
model outputs with reference summaries using ROUGE and BERTScore. These metrics
are useful for prompt iteration but do not prove factual faithfulness by
themselves.

## Configuration And Secrets

Tracked files only contain placeholders. Real credentials should live in ignored
`.env` files or deployment secret stores.

Backend configuration is read from:

```text
Backend Development/.env
```

Important variables:

- `LLM_PROVIDER`: `qwen` or `gemini`.
- `DASHSCOPE_API_KEY`: required when `LLM_PROVIDER=qwen`.
- `GOOGLE_API_KEY`: required when `LLM_PROVIDER=gemini`.
- `APIFY_ENABLED`: set `true` only when Apify credentials and router task are
  configured.
- `APIFY_API_TOKEN`, `APIFY_TASK_ROUTER`: required for the specialized Apify
  router path.

Frontend build-time configuration is read from:

```text
Browser extension Dev/extension-ui/.env
```

Common frontend variables:

- `VITE_BACKEND_BASE_URL`
- `VITE_MAX_CONCURRENT_ANALYSES`

## Public-Release Notes

- No license is currently included. Add a license only after the team confirms
  the intended open-source terms.
- This is a team capstone project. Add a short, accurate personal contribution
  section before using the repository in an individual job application.
- If any real API key was ever committed in another clone or branch, rotate it
  before making the repository public.
