// ----------------------------------------------------
// Storage keys
//
// Layout overview
// ----------------------------------------------------
// 1. STORAGE_KEYS.* names the *fields* that make up an analysis snapshot.
//    These names are NOT used as top-level chrome.storage.local keys on
//    their own anymore — they are always namespaced via tabKey(tabId, field)
//    so that multiple tabs can run analyses in parallel without overwriting
//    each other.
//
// 2. tabKey(tabId, field) namespaces a per-tab snapshot under
//    `tab:${tabId}:${field}`. Every state writer in `analysisState.js`
//    takes an explicit `tabId` and writes only into this namespace.
//
// 3. urlCacheKey(url) namespaces a TTL-bounded recovery snapshot under
//    `urlCache:${normalized_url}`. Closed tabs flush their final state here
//    so that re-opening the same URL within the TTL restores the result
//    instead of forcing the user to re-run the LLM pipeline.

export const STORAGE_KEYS = {
  status: "analysisStatus",
  result: "analysisResult",
  error: "analysisError",
  errorCode: "analysisErrorCode",
  pageUrl: "analysisPageUrl",
  step: "analysisStep",
  detail: "analysisDetail",
  progress: "analysisProgress",
  count: "analysisCommentCount",
  loadedCount: "analysisLoadedCommentCount",
  backendCount: "analysisBackendCommentCount",
  warning: "analysisWarning",
  sessionId: "analysisSessionId",
  taskId: "analysisTaskId",
  updatedAt: "analysisUpdatedAt",
  analysisAvailability: "analysisAvailability",
  // The mode ("basic" | "deep_comments") of the currently-loading run.
  // Written by background.js at the start of performAnalysis so the popup
  // can pick the right handler when it has to recover a stuck loading
  // state (MV3 service worker eviction during long deep-mode fetches).
  mode: "analysisMode"
};

// Logical fields recorded in a tab snapshot. Used to validate which keys
// `setAnalysisState` is allowed to namespace into `tab:<id>:*`.
export const TAB_STATE_FIELDS = Object.freeze(Object.values(STORAGE_KEYS));

export const TAB_KEY_PREFIX = "tab:";
export const URL_CACHE_PREFIX = "urlCache:";

// 30 minutes — long enough to cover "user closed by mistake" and tab-restore,
// short enough that a stale LLM summary doesn't linger past the user's
// actual context. Tweakable via the analysisConfig consumer if needed.
export const URL_CACHE_TTL_MS = 30 * 60 * 1000;

/**
 * Return the storage key used to mirror a flat field into a per-tab snapshot.
 *
 * Example:
 *   tabKey(123, STORAGE_KEYS.status) === "tab:123:analysisStatus"
 */
export function tabKey(tabId, field) {
  return `${TAB_KEY_PREFIX}${tabId}:${field}`;
}

/**
 * Build the list of every namespaced key for a tabId. Used when reading or
 * deleting an entire tab snapshot in one chrome.storage call.
 */
export function allTabKeysFor(tabId) {
  return TAB_STATE_FIELDS.map((field) => tabKey(tabId, field));
}

/**
 * URL cache keys are derived from a normalized URL. We hash by stripping the
 * fragment, dropping common tracking params, and lower-casing the host. The
 * goal isn't cryptographic — just stable enough that
 *   https://www.youtube.com/watch?v=abc&utm_source=foo
 * and
 *   https://www.youtube.com/watch?v=abc
 * collapse to the same cache slot.
 *
 * We also canonicalize platform-specific review-tab URLs back to the product
 * (PDP) form. Some sites expose the same review corpus under two paths — e.g.
 * BestBuy renders reviews inline at /product/<slug>/<sku> with a
 * #tabbed-customerreviews anchor, AND at the standalone path
 * /product/<slug>/<sku>/sku/<num>/reviews. Treating both as the same run
 * avoids cancel-and-restart churn when the user clicks "more reviews" mid-run.
 */
const BESTBUY_REVIEW_TAB_RE = /^(\/product\/[^/]+\/[^/]+)\/sku\/[^/]+\/reviews\/?$/i;

function canonicalizePathname(host = "", pathname = "") {
  const h = host.toLowerCase();
  if (h.endsWith("bestbuy.com")) {
    const m = BESTBUY_REVIEW_TAB_RE.exec(pathname);
    if (m) return m[1];
  }
  return pathname;
}

export function normalizeUrlForCache(url = "") {
  if (!url) return "";
  try {
    const parsed = new URL(url);
    const drop = new Set([
      "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
      "fbclid", "gclid", "mc_eid", "mc_cid", "ref", "ref_src", "ref_url"
    ]);
    const params = new URLSearchParams();
    for (const [k, v] of parsed.searchParams.entries()) {
      if (!drop.has(k.toLowerCase())) params.append(k, v);
    }
    const search = params.toString();
    const host = parsed.host.toLowerCase();
    const path = canonicalizePathname(host, parsed.pathname);
    return `${parsed.protocol}//${host}${path}${search ? `?${search}` : ""}`;
  } catch {
    return url;
  }
}

/**
 * Returns true when two URLs should be treated as the same analysis run —
 * i.e. their normalized forms are identical. Use this anywhere we'd otherwise
 * compare raw URL strings to decide whether to cancel an in-flight run, fire
 * an auto-start, or invalidate a snapshot.
 */
export function urlsRunEquivalent(a = "", b = "") {
  if (a === b) return true;
  if (!a || !b) return false;
  return normalizeUrlForCache(a) === normalizeUrlForCache(b);
}

export function urlCacheKey(url) {
  return `${URL_CACHE_PREFIX}${normalizeUrlForCache(url)}`;
}
