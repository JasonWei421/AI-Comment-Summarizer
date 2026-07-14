// Backend API root for /api/analyze, /api/cancel, /api/platform-profile.
//
// Build-time injection follows the same pattern as MAX_CONCURRENT_ANALYSES:
// the `__INJECT_BACKEND_BASE_URL__` sentinel is replaced by the
// `inject-extension-env` Vite plugin (see vite.config.js) with the value of
// `VITE_BACKEND_BASE_URL` from the build environment. Untouched sentinel
// (vite dev mode) or empty env var falls back to localhost so no .env file
// is required for local development.
export const BACKEND_BASE_URL = (() => {
  const raw = "__INJECT_BACKEND_BASE_URL__";
  if (!raw || raw.startsWith("__INJECT_")) {
    return "http://localhost:8000";
  }
  // Strip trailing slash so `${BACKEND_BASE_URL}/api/...` doesn't double up.
  return raw.replace(/\/+$/, "");
})();

export const MIN_BASIC_COMMENTS = 10;
export const MIN_DEEP_COMMENTS = 5;

export const REVIEW_PLATFORM_KEYS = new Set([
  "amazon_reviews",
  "booking_reviews",
  "google_reviews"
]);

// Maximum number of `/api/analyze` requests that may run in parallel.
//
// The sentinel `__INJECT_MAX_CONCURRENT_ANALYSES__` is replaced at build time
// by the `inject-extension-env` Vite plugin (see `vite.config.js`) with the
// value of `VITE_MAX_CONCURRENT_ANALYSES` from `.env`. If the sentinel is
// left untouched (e.g. running under `vite dev` without going through the
// production build), `parseInt` returns NaN and we fall back to 2.
export const MAX_CONCURRENT_ANALYSES = (() => {
  const raw = "__INJECT_MAX_CONCURRENT_ANALYSES__";
  const parsed = parseInt(raw, 10);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : 2;
})();
