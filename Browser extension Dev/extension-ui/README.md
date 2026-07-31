# Extension UI

Vue 3 + Vite source for the Chrome Manifest V3 popup extension. The production
build writes a `dist/` folder that Chrome loads as an unpacked extension.

See the root [README](../../README.md) for end-to-end setup and
[`public/comments/RANKING_ALGORITHM_SIMPLE.md`](public/comments/RANKING_ALGORITHM_SIMPLE.md)
for the comment-importance formula used by the popup.

## Folder Layout

```text
extension-ui/
+-- public/
|   +-- manifest.json              # MV3 manifest
|   +-- background.js              # service worker, backend calls, cancellation
|   +-- content/
|   |   +-- commentDetector.js      # detects comment surfaces and autostart
|   +-- analysis/
|   |   +-- analysisState.js        # per-tab snapshot storage
|   |   +-- analysisHelpers.js      # loading messages and score normalization
|   +-- comments/
|   |   +-- commentRanking.js       # ranking and diverse representative selection
|   |   +-- commentUtils.js
|   |   +-- RANKING_ALGORITHM_SIMPLE.md
|   |   +-- RANKING_ALGORITHM.md
|   +-- constants/
|       +-- platforms.js
|       +-- storageKeys.js
|       +-- analysisConfig.js
|       +-- errorCodes.js
+-- src/
    +-- App.vue
    +-- main.js
    +-- style.css
    +-- components/
        +-- SettingsDrawer.vue
        +-- SentimentGauge.vue
        +-- DeepInsightSection.vue
        +-- GoldenCommentsSection.vue
        +-- LoadingState.vue
        +-- CancelledState.vue
        +-- ErrorState.vue
        +-- NoCommentsState.vue
        +-- InitialState.vue
        +-- BaseStateCard.vue
```

## Development

```bash
npm install
npm run build
```

Optional rebuild-on-save:

```bash
npm run build -- --watch
```

Chrome MV3 loads the bundled `dist/` folder. Reload the extension in
`chrome://extensions/` after each build.

## Configuration

Copy `.env.example` to `.env` if you need to override defaults.

- `VITE_BACKEND_BASE_URL`: optional backend URL injected at build time. Empty
  values fall back to `http://localhost:8000`.
- `VITE_MAX_CONCURRENT_ANALYSES`: maximum concurrent backend analysis requests.

## Architecture

`commentDetector.js` runs in the page and sends `COMMENTS_DETECTED` to the
service worker. The service worker decides whether to auto-start, calls the
FastAPI backend, handles cancellation, and stores per-tab analysis state in
`chrome.storage.local`. The popup reads that snapshot and renders the state
machine: idle, loading, result, cancelled, or error.

Cancellation is designed to survive Manifest V3 service worker restarts by
including `taskId`, `sessionId`, and URL details in cancel messages.

## Key References

- Comment ranking and LLM anchoring:
  [`public/comments/RANKING_ALGORITHM_SIMPLE.md`](public/comments/RANKING_ALGORITHM_SIMPLE.md)
- Backend API contract: `POST /api/analyze` and `POST /api/cancel` in
  `../../Backend Development/main.py`
- Per-tab snapshot keys:
  [`public/constants/storageKeys.js`](public/constants/storageKeys.js)
- Platform metadata:
  [`public/constants/platforms.js`](public/constants/platforms.js)
