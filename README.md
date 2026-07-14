# 🚀 Capstone Project — Group CS6: AI Comment Summarizer

Chrome extension that, in one click on any supported web page, produces an
**opinion-balanced summary** of the comment section. Anchors the LLM-generated
summary on the most representative voices (not just the most up-voted ones) and
surfaces a contrasting minority opinion alongside the dominant view.

Supported platforms today (auto-detected by URL): **YouTube, Reddit, X /
Twitter, TikTok, LinkedIn, Bilibili, Google Maps Reviews, Amazon Reviews,
BestBuy, Booking, Agoda, Facebook, Instagram**, plus a **Generic fallback** for
any unmatched review-bearing page.

---

## 💻 Tech Stack

* **Frontend** — Vue 3 (Composition API) + Vite, Chrome MV3 popup
  (`default_popup` — not Side Panel), Echarts for sentiment / behaviour
  visualisation.
* **Backend** — Python, FastAPI, Uvicorn, Playwright (headless Chromium)
  for deep-mode scraping, optional Apify integration for managed
  review-platform tasks.
* **AI / LLM** — Pluggable provider via `LLM_PROVIDER`:
  * `qwen` (default in practice): Qwen via DashScope's OpenAI-compatible
    endpoint.
  * `gemini`: Google Gemini (`gemini-2.5-flash-lite`) via `langchain-google-genai`.

  Anchored-summary pipeline: pre-rank comments by importance, split into
  HIGH-IMPORTANCE / OTHER groups in the prompt, instruct the LLM to ground
  its synthesis on the high-importance group. See
  [`Browser extension Dev/extension-ui/public/comments/RANKING_ALGORITHM_SIMPLE.md`](Browser%20extension%20Dev/extension-ui/public/comments/RANKING_ALGORITHM_SIMPLE.md).

---

## 📁 Directory Structure

```text
Capstone-CS6/
├── Browser extension Dev/        # Chrome extension
│   └── extension-ui/             # Vue 3 source + popup + content script
│       ├── public/
│       │   ├── background.js     # MV3 service worker
│       │   ├── comments/         # Ranking algorithm + spec md
│       │   ├── analysis/         # Per-tab snapshot + storage helpers
│       │   ├── content/          # Comment detector content script
│       │   └── constants/        # Platforms, storage keys, configs
│       └── src/                  # Vue popup components + SettingsDrawer
├── Backend Development/
│   ├── main.py                   # FastAPI entry (`/api/analyze`, `/api/cancel`)
│   ├── Scraper/                  # Normal + Deep scraper layer (see Scraper/README.md)
│   ├── Model/                    # LLM agents + provider switch (Qwen / Gemini)
│   ├── prompt_eval/              # ROUGE + BERTScore harness
│   ├── verification/             # Backend / scraper / model integration checks
│   └── .env                      # ⚠️ API keys (DO NOT COMMIT)
├── module/                       # Legacy notebooks (experimental)
├── .gitignore
└── README.md
```

---

## 🛠 Workflow & Collaboration Guidelines

We follow a strict **"Individual Branch → Pull Request → Main"** model.

### ⚠️ Strict Rule: No Direct Commits to Main

* **Direct pushes to `main` are prohibited.**
* All development happens on a personal branch and lands on `main` via PR.

### 1. Branch Management

Every member uses a personal branch.

* **Naming convention:** `module-NAME` or `feature-NAME` (e.g.
  `feature-FE-charts`, `module-JIATAO`).
* **Create your branch:**

  ```bash
  git checkout main && git pull origin main
  git checkout -b feature-YOURNAME
  git push -u origin feature-YOURNAME
  ```

### 2. Integration Process

* Develop on your personal branch.
* Open a Pull Request to merge into `main`.
* At least one team member reviews before merge.

---

## 🚀 How to Run the Project Locally

### ⚠️ Prerequisites for the Backend

You **must** install the Playwright browsers once, otherwise deep-mode
scraping crashes:

```bash
cd "Backend Development"
pip install -r requirements.txt
playwright install chromium
```

### Starting the Application

Open **two terminals**.

**Terminal 1 — Backend (FastAPI):**

```bash
cd "Backend Development"
# venv activated
uvicorn main:app --reload
# Listens on http://127.0.0.1:8000
```

**Terminal 2 — Frontend (Chrome extension):**

```bash
cd "Browser extension Dev/extension-ui"
# Run `npm install` once first
npm run build
```

After `npm run build` finishes a `dist/` folder appears. Load it in Chrome:

1. Open `chrome://extensions/`.
2. Enable **Developer mode** (top-right toggle).
3. Click **Load unpacked** → select the `dist/` folder.
4. Pin the extension to the toolbar and open any page from the supported
   platform list above to test.

---

## 🧪 How to Test the Backend Independently

### Environment configuration

Create `Backend Development/.env`. You only need to populate keys for the
LLM provider you plan to use; the other block can stay empty.

```env
# --- LLM provider switch ---
LLM_PROVIDER=qwen          # or "gemini"

# --- Qwen / DashScope (default) ---
DASHSCOPE_API_KEY=...
QWEN_MODEL=qwen3.5-flash
QWEN_BASE_URL=https://dashscope-intl.aliyuncs.com/compatible-mode/v1
QWEN_ENABLE_THINKING=false

# --- Gemini (alternative) ---
GOOGLE_API_KEY=...
GEMINI_MODEL=gemini-2.5-flash-lite

# --- LLM resilience controls (optional, defaults are fine) ---
LLM_MAX_CONCURRENCY=2
LLM_RETRY_MAX_ATTEMPTS=3
LLM_RETRY_INITIAL_DELAY_S=1.0
LLM_RETRY_MAX_DELAY_S=30.0

# --- Apify (optional — enables managed deep-mode scraping for
#     mainstream sites like Amazon / Booking / BestBuy) ---
APIFY_ENABLED=false
APIFY_API_TOKEN=...
APIFY_TASK_ROUTER=...
APIFY_ASSIST_TRIGGER_COUNT=100
APIFY_TIMEOUT_SECONDS=180
```

### Probe the analyze endpoint

Works on any supported platform URL (not just YouTube):

```bash
curl -sS -X POST http://127.0.0.1:8000/api/analyze \
  -H "Content-Type: application/json" \
  -d '{
        "page_url":"https://www.youtube.com/watch?v=KDorKy-13ak",
        "mode":"basic",
        "raw_html":"<html>...</html>"
      }' \
| python -m json.tool
```

`mode` can be `basic` (parses the supplied `raw_html`) or `deep_comments`
(spins up Playwright on the backend). The `raw_html` field is the comment
section's outer HTML — for `basic` it's required; for `deep_comments` it's
optional and used as a seed when present.

---

## 📅 Agile Sprint Plan (historical record)

Use `[x]` for done, `[ ]` for not yet. Items below capture what each weekly
sprint produced. Keep this section for the audit trail; it isn't the
authoritative "current capability" list — that lives in the tech stack &
supported-platform section above.

### 🏁 Week 5: Real Data Integration

- [x] **[Frontend]** `chrome.tabs.query` to fetch the active-tab URL.
- [x] **[Frontend]** Pass the real URL in the request payload.
- [x] **[Frontend]** Multi-stage loading messages + localised UI.
- [x] **[Backend]** Python scraper that fetches the top 50–100 comments.
- [x] **[Backend]** Upgrade scraper to headless Playwright.
- [x] **[Backend]** Data-cleaning pipeline (HTML, emoji, short stubs).
- [x] **[AI/LLM]** Prompt stress-testing on real corpora.

### 📊 Week 6: Multi-Agent Architecture & Data Viz

- [x] **[Frontend]** Echarts radar (`behavior`) + gauge (`sentiment`).
- [x] **[Frontend]** Move ranking signal calculation to the frontend.
- [x] **[AI/LLM]** Move agent orchestration onto LangChain primitives.
- [x] **[AI/LLM]** Expert agents: `summary`, `profile`, `sentiment`, `coordinator`.
- [x] **[Backend]** Async `run_in_threadpool` to avoid blocking.

### 🛡️ Week 7: Two-Stage Architecture, Cancel Button, Fast Path

- [x] **[Frontend]** In-progress **Cancel Analysis** button.
- [x] **[Frontend]** Two-action result footer: Clear / Deep Analysis.
- [x] **[Frontend]** Lightweight content-script extraction for the first pass.
- [x] **[Frontend]** Local-side calculation for radar / sentiment / ranking.
- [x] **[Backend]** Two-stage pipeline: basic (fast) + `deep_comments` (rich).
- [x] **[Backend]** API contract: `mode`, `fetch_comments`, richer payloads.
- [x] **[Backend]** Scraper enrichment: likes / timestamps / metadata.
- [x] **[Backend]** In-memory caching (per-URL, 30 min TTL).
- [x] **[Backend]** Scraper hardening: pagination, `TargetClosedError`, anti-bot.
- [x] **[AI/LLM]** Super-prompt + Pydantic structured output.
- [x] **[AI/LLM]** Pre-LLM sanitisation for slang / noise / safety triggers.

### 🚀 Week 8: Deep Analysis Maturation & Scaling

- [x] **[Backend/AI]** Finalise the deep-analysis pipeline + LLM-based scraping.
- [x] **[Backend/AI]** Fix context-window truncation past 50 comments.
- [x] **[Backend/AI]** Map-Reduce chunking for long contexts.
- [x] **[Backend]** Merge fast-path + deep-path results gracefully.
- [x] **[Backend]** True backend task cancellation via `cancel_event`.
- [x] **[Frontend]** Behavior Radar dimensions:
  Participation / Expertise / Constructiveness / Consensus / Freshness.

### 🐛 Week 9: Beta Testing & Bug Bash

- [x] **[All]** Cross-testing on extreme scenarios (0 comments, restricted pages, …).
- [ ] **[Backend]** Cloud deployment of the FastAPI backend.
- [x] **[Frontend]** Echarts on-demand loading to shrink the bundle.
- [x] **[Frontend]** Refine scrollbar aesthetics and scaling.
- [x] **[Frontend]** "Source attribution" — golden comments alongside the summary.

### 📈 Week 10: Algorithm Polish & Anchored Summarisation

- [x] **[All]** Unified ranking formula with temporal-confidence weight `α`.
- [x] **[All]** LLM anchoring: top-K split (HIGH-IMPORTANCE / OTHER) in the prompt.
- [x] **[All]** Weighted headline sentiment $\widehat{V}$ (gauge weighted, bars not).
- [x] **[All]** Layered summary-first popup design.

### 🛠 Week 11: Extension UX Overhaul & Reliability

- [x] **[Frontend]** Settings drawer + per-platform brand-color icons.
- [x] **[Frontend]** Header utility cluster (Clear + gear with state dot).
- [x] **[Frontend]** Popup auto-sizes to content per state.
- [x] **[Frontend]** SW-restart-resilient cancel (hot path + cold path).
- [x] **[Frontend]** Run-equivalent URL normalisation (BestBuy review-tab case).
- [x] **[Scraper]** No-growth early stop in `scroll_for_comments` + adaptive loops.
- [x] **[Scraper]** Ad / sponsored label filter in load-more click detection.

### 🎬 Week 12: Final Delivery & Presentation

- [ ] **[All]** Code freeze; final production build.
- [ ] **[All]** Final report + demo video.

---

## Backend Verification Layout

Backend verification modules live under `Backend Development/verification/`,
organised by layer (backend / scraper / model). The list below is current at
final-report time — run `find Backend\ Development/verification -name '*.py'`
to enumerate.

```text
Backend Development/verification/
├── backend/
│   ├── basic_comment_cache.py
│   └── linkedin_basic_backend_route.py
├── scraper/
│   ├── deep_analysis_uses_basic_comments.py
│   ├── deep_analysis_cancellation.py
│   ├── deep_comment_cache.py
│   ├── bestbuy_fast_fallback.py
│   ├── bilibili_text_truncation.py
│   ├── booking_basic_extraction.py
│   ├── comment_cleaner_ui_cta.py
│   ├── content_noise_primitives.py
│   ├── extreme_scenarios.py
│   ├── linkedin_apify_platform.py
│   ├── linkedin_feed_focused_post.py
│   ├── linkedin_feed_url_synthesis.py
│   ├── linkedin_normal_parser.py
│   ├── linkedin_obfuscated_feed.py
│   ├── non_analyzable_aggregator_gate.py
│   ├── tiktok_text_truncation.py
│   ├── twitter_comments_apify_platform.py
│   ├── x_discover_more_boundary.py
│   ├── x_promoted_tweet_filter.py
│   └── youtube_basic_likes.py
└── model/
    ├── chunking_behavior.py
    ├── context_temporal_validity.py
    ├── llm_content_filter_fallback.py
    └── agent_pipeline_runner.py
```

Run the automated verification suite with `unittest`:

```bash
cd "Backend Development"
# Examples — substitute the modules you want to run, or use discovery.
..\venv\Scripts\python.exe -m unittest \
  verification.backend.basic_comment_cache \
  verification.scraper.deep_analysis_uses_basic_comments \
  verification.scraper.deep_analysis_cancellation \
  verification.scraper.deep_comment_cache \
  verification.model.chunking_behavior

# Or auto-discover everything under verification/:
..\venv\Scripts\python.exe -m unittest discover -s verification -p "*.py"
```

`verification/model/agent_pipeline_runner.py` remains a direct runner for
manual LLM pipeline checks (not a unittest module).
