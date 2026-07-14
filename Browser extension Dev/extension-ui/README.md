# Extension UI (Vue 3 + Chrome MV3)

Chrome extension popup for the AI Comment Summarizer. Vue 3 + Vite source
compiled into a `dist/` folder that Chrome loads as an unpacked extension.

See the root [`README.md`](../../README.md) for end-to-end setup and the
[ranking algorithm spec](public/comments/RANKING_ALGORITHM_SIMPLE.md) for
the comment-importance formula the popup consumes.

## Folder layout

```text
extension-ui/
├── public/
│   ├── manifest.json           # MV3 manifest (popup, content script, perms)
│   ├── background.js           # Service worker — owns activeRuns, fetch,
│   │                           # cancel pipeline, navigation listeners
│   ├── content/
│   │   └── commentDetector.js  # Detects comment surfaces, fires autostart
│   ├── analysis/
│   │   ├── analysisState.js    # Per-tab snapshot read/write, URL cache TTL
│   │   └── analysisHelpers.js  # Loading-message builders, score normalising
│   ├── comments/
│   │   ├── commentRanking.js   # S(c), α-weighted ranking, diverse selection
│   │   ├── commentUtils.js     # Shared comment-shape helpers
│   │   ├── RANKING_ALGORITHM_SIMPLE.md  # Formal spec
│   │   └── RANKING_ALGORITHM.md         # Detailed (Chinese)
│   └── constants/
│       ├── platforms.js        # ADAPTED_PLATFORMS + per-platform icon meta
│       ├── storageKeys.js      # tab-snapshot keys + URL normalisation
│       ├── analysisConfig.js   # MIN_DEEP_COMMENTS etc.
│       └── errorCodes.js
└── src/
    ├── App.vue                 # Popup root + header utilities + footer
    ├── main.js                 # Vue entrypoint
    ├── style.css               # Global tokens + popup sizing
    └── components/
        ├── SettingsDrawer.vue       # Auto-start preferences drawer
        ├── SentimentGauge.vue       # 1–5 weighted headline gauge
        ├── DeepInsightSection.vue   # Deep-mode audience + behaviour cards
        │                            #   (renders the 5-axis behaviour scores
        │                            #    as horizontal bars; the legacy
        │                            #    Echarts radar component was retired)
        ├── GoldenCommentsSection.vue
        ├── LoadingState.vue
        ├── CancelledState.vue
        ├── ErrorState.vue
        ├── NoCommentsState.vue
        ├── InitialState.vue
        └── BaseStateCard.vue
```

## Development

```bash
# Once, the first time:
npm install

# Production build → outputs dist/
npm run build

# Optional: rebuild on save while developing
npm run build -- --watch
```

The extension is NOT served by Vite's dev server — Chrome MV3 needs the
bundled `dist/` folder. Reload the extension in `chrome://extensions/`
after every build (or click the circular-arrow next to the extension
card).

## Loading the extension in Chrome

1. Open `chrome://extensions/`.
2. Toggle **Developer mode** (top-right).
3. Click **Load unpacked** → pick the freshly built `dist/` folder.
4. Pin the icon to the toolbar.

## Architecture in one paragraph

`commentDetector.js` runs in the page and sends `COMMENTS_DETECTED` to the
service worker (`background.js`). The service worker decides whether to
auto-start, owns the `fetch` to the backend, and stores per-tab analysis
state in `chrome.storage.local` keyed by `tab:<tabId>:*`. The popup
(`src/App.vue`) reads that snapshot via the `analysis/analysisState.js`
helpers and paints the state-machine UI (idle → loading → result /
cancelled / error). Cancellation works even when MV3 evicts the service
worker mid-deep-run because the popup forwards `taskId / sessionId / url`
on every cancel message — see `cancelRun`'s hot-vs-cold-path comment in
`background.js`.

## Key references

* **Comment ranking & LLM anchoring** —
  [`public/comments/RANKING_ALGORITHM_SIMPLE.md`](public/comments/RANKING_ALGORITHM_SIMPLE.md)
* **Backend API contract** — `POST /api/analyze` and `POST /api/cancel`
  defined in `../../Backend Development/main.py`
* **Per-tab snapshot keys** —
  [`public/constants/storageKeys.js`](public/constants/storageKeys.js)
  (also where `normalizeUrlForCache` + `urlsRunEquivalent` live)
* **Platform brand metadata** —
  [`public/constants/platforms.js`](public/constants/platforms.js)
