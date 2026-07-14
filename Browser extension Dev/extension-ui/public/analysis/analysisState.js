import {
  STORAGE_KEYS,
  TAB_STATE_FIELDS,
  TAB_KEY_PREFIX,
  URL_CACHE_PREFIX,
  URL_CACHE_TTL_MS,
  tabKey,
  allTabKeysFor,
  urlCacheKey,
  normalizeUrlForCache
} from "../constants/storageKeys.js";
import { ERROR_CODES } from "../constants/errorCodes.js";

// ----------------------------------------------------
// Analysis state helpers — fully tab-scoped.
//
// Every state writer in this module takes an explicit `tabId` and writes
// only into the `tab:<tabId>:*` namespace. The legacy flat-key layout
// (`STORAGE_KEYS.*` written at the top of chrome.storage.local) has been
// removed: with multiple analyses running in parallel there is no longer
// a single "current run" whose state could be reflected at the flat keys.
//
// Staleness checks for cross-await safety also read from the tab snapshot,
// so each analysis is fully isolated from the others. Run-identity checks
// against in-memory `activeRuns` live in `background.js`.
// ----------------------------------------------------
const debugState = (stage, payload = {}) => {
  console.debug(`[analysisState][${stage}]`, payload);
};

const buildTabPayload = (tabId, partial) => {
  if (!tabId || !partial) return null;
  const out = {};
  for (const key of Object.keys(partial)) {
    if (TAB_STATE_FIELDS.includes(key)) {
      out[tabKey(tabId, key)] = partial[key];
    }
  }
  // Always stamp the snapshot's freshness so the popup can detect stale
  // mirrors when it does a "read latest" on tab switch.
  out[tabKey(tabId, STORAGE_KEYS.updatedAt)] = Date.now();
  return out;
};

export const notifyUiStateChanged = (payload = {}) => {
  if (!payload.tabId) {
    debugState("notifyUiStateChanged:missingTabId", payload);
  }
  debugState("notifyUiStateChanged", payload);
  try {
    chrome.runtime.sendMessage(
      {
        action: "ANALYSIS_STATE_UPDATED",
        ...payload
      },
      () => {
        void chrome.runtime?.lastError;
      }
    );
  } catch {
    // popup may be closed
  }
};

/**
 * Write `partial` into the per-tab snapshot for `tabId`. No flat-key writes.
 * Caller is responsible for ensuring the run still owns the tab — use
 * `safeSetAnalysisStateForSession` if you want session-staleness enforcement.
 */
export const setAnalysisState = async (tabId, partial, notifyPayload = {}) => {
  if (!tabId) {
    console.warn("[analysisState] setAnalysisState called without tabId — write skipped.", {
      partialKeys: Object.keys(partial || {})
    });
    return;
  }

  const stamped = {
    ...partial,
    [STORAGE_KEYS.updatedAt]: Date.now()
  };
  const writes = buildTabPayload(tabId, stamped);

  debugState("setAnalysisState:beforeWrite", {
    tabId,
    fields: Object.keys(stamped),
    status: stamped?.[STORAGE_KEYS.status],
    sessionId: stamped?.[STORAGE_KEYS.sessionId],
    taskId: stamped?.[STORAGE_KEYS.taskId],
    errorCode: stamped?.[STORAGE_KEYS.errorCode] || ""
  });

  try {
    await chrome.storage.local.set(writes);
  } catch (error) {
    console.error("[analysisState] Failed to persist tab snapshot.", {
      tabId,
      keys: Object.keys(writes),
      message: error?.message || String(error)
    });
    throw error;
  }

  notifyUiStateChanged({ tabId, ...notifyPayload });
};

/**
 * Read just the (sessionId, status) pair from a tab snapshot — used by
 * `safeSetAnalysisStateForSession` to decide whether the calling run is
 * still the live owner of this tab.
 */
const readTabRunIdentity = async (tabId) => {
  if (!tabId) return { sessionId: "", status: "" };
  const keys = [
    tabKey(tabId, STORAGE_KEYS.sessionId),
    tabKey(tabId, STORAGE_KEYS.status)
  ];
  const data = await chrome.storage.local.get(keys);
  return {
    sessionId: data[tabKey(tabId, STORAGE_KEYS.sessionId)] || "",
    status: data[tabKey(tabId, STORAGE_KEYS.status)] || ""
  };
};

/**
 * Write `partial` into the tab snapshot only if the recorded sessionId on
 * that tab still matches `sessionId`. Returns `true` on write, `false` when
 * the run has been superseded (tab snapshot now reflects a newer session).
 *
 * Also short-circuits "loading" writes once the tab has reached a terminal
 * state (`done`, `error`, `cancelled`) — useful when a stale progress timer
 * fires after the run already finished.
 */
export const safeSetAnalysisStateForSession = async (
  tabId,
  sessionId,
  partial,
  notifyPayload = {}
) => {
  if (!tabId || !sessionId) {
    console.warn("[analysisState] safeSet called without tabId/sessionId.", {
      tabId, sessionId, partialKeys: Object.keys(partial || {})
    });
    return false;
  }

  const identity = await readTabRunIdentity(tabId);

  if (identity.sessionId && identity.sessionId !== sessionId) {
    debugState("safeSet:staleSession", {
      tabId,
      sessionId,
      currentSessionId: identity.sessionId,
      partialKeys: Object.keys(partial || {})
    });
    return false;
  }

  if (
    partial?.[STORAGE_KEYS.status] === "loading" &&
    identity.status &&
    identity.status !== "loading" &&
    identity.status !== "cancelling"
  ) {
    debugState("safeSet:terminalStatusGuard", {
      tabId,
      sessionId,
      currentStatus: identity.status,
      partialKeys: Object.keys(partial || {})
    });
    return false;
  }

  await setAnalysisState(
    tabId,
    {
      ...partial,
      [STORAGE_KEYS.sessionId]: sessionId
    },
    notifyPayload
  );
  return true;
};

export const claimSessionOwnership = async ({
  tabId,
  sessionId,
  taskId,
  pageUrl,
  status = "loading",
  step = "Preparing request",
  detail = "Preparing analysis request...",
  progress = 0,
  count = 0,
  loadedCount = 0,
  backendCount = 0,
  warning = "",
  // "basic" | "deep_comments" — persisted so the popup's stuck-state
  // recovery path knows which mode to re-issue if it needs to fall back
  // to backend cache after the SW gets MV3-evicted mid-fetch.
  mode = ""
}) => {
  debugState("claimSessionOwnership", {
    tabId, sessionId, taskId, pageUrl, status, step, progress, mode
  });

  await setAnalysisState(
    tabId,
    {
      [STORAGE_KEYS.status]: status,
      [STORAGE_KEYS.result]: null,
      [STORAGE_KEYS.error]: "",
      [STORAGE_KEYS.errorCode]: "",
      [STORAGE_KEYS.pageUrl]: pageUrl,
      [STORAGE_KEYS.step]: step,
      [STORAGE_KEYS.detail]: detail,
      [STORAGE_KEYS.progress]: progress,
      [STORAGE_KEYS.count]: count,
      [STORAGE_KEYS.loadedCount]: loadedCount,
      [STORAGE_KEYS.backendCount]: backendCount,
      [STORAGE_KEYS.warning]: warning,
      [STORAGE_KEYS.sessionId]: sessionId,
      [STORAGE_KEYS.taskId]: taskId,
      [STORAGE_KEYS.mode]: mode
    },
    { status, sessionId, taskId }
  );
};

export const setInvalidPageErrorState = async (tabId) => {
  debugState("setInvalidPageErrorState", { tabId });

  await setAnalysisState(
    tabId,
    {
      [STORAGE_KEYS.status]: "error",
      [STORAGE_KEYS.result]: null,
      [STORAGE_KEYS.error]: "Cannot analyze internal browser pages. Please open a valid webpage.",
      [STORAGE_KEYS.errorCode]: ERROR_CODES.INVALID_PAGE,
      [STORAGE_KEYS.pageUrl]: "",
      [STORAGE_KEYS.step]: "Invalid page",
      [STORAGE_KEYS.detail]: "Internal browser pages are not supported.",
      [STORAGE_KEYS.progress]: 100,
      [STORAGE_KEYS.count]: 0,
      [STORAGE_KEYS.loadedCount]: 0,
      [STORAGE_KEYS.backendCount]: 0,
      [STORAGE_KEYS.warning]: "",
      [STORAGE_KEYS.sessionId]: "",
      [STORAGE_KEYS.taskId]: ""
    },
    { status: "error", errorCode: ERROR_CODES.INVALID_PAGE }
  );
};

// ----------------------------------------------------
// Per-tab snapshot reads / clears (consumed by background lifecycle hooks
// and the popup).
// ----------------------------------------------------

/**
 * Read every namespaced field for a tab and return them under the original
 * STORAGE_KEYS names. Missing fields are returned as `undefined` so the
 * caller can detect "no snapshot yet" by checking e.g. status === undefined.
 */
export const readTabSnapshot = async (tabId) => {
  if (!tabId) return null;
  const keys = allTabKeysFor(tabId);
  const data = await chrome.storage.local.get(keys);

  const snapshot = {};
  let anyPresent = false;
  for (const field of TAB_STATE_FIELDS) {
    const value = data[tabKey(tabId, field)];
    if (value !== undefined) anyPresent = true;
    snapshot[field] = value;
  }
  return anyPresent ? snapshot : null;
};

/**
 * Write a partial state update directly into a specific tab's snapshot,
 * bypassing the session-staleness check. Use sparingly — typically for
 * cancellations and lifecycle archives where the caller knows it must
 * land regardless of whether another run has taken over.
 */
export const writeTabSnapshotPartial = async (tabId, partial) => {
  if (!tabId || !partial) return;
  const writes = buildTabPayload(tabId, partial);
  await chrome.storage.local.set(writes);
  debugState("writeTabSnapshotPartial", {
    tabId,
    fields: Object.keys(partial)
  });
};

/**
 * Wipe the tab snapshot. Called from background.js when a tab is closed,
 * navigates to a different URL (real navigation or SPA pushState), or the
 * popup explicitly clears the analysis.
 */
export const clearTabSnapshot = async (tabId) => {
  if (!tabId) return;
  await chrome.storage.local.remove(allTabKeysFor(tabId));
  debugState("clearTabSnapshot", { tabId });
};

// ----------------------------------------------------
// URL-keyed cache for tab close / reopen recovery (30-min TTL).
// ----------------------------------------------------

export const writeUrlCache = async (url, snapshot) => {
  const cleanUrl = normalizeUrlForCache(url);
  if (!cleanUrl || !snapshot) return;
  const key = urlCacheKey(cleanUrl);
  const payload = {
    snapshot,
    cachedAt: Date.now(),
    expiresAt: Date.now() + URL_CACHE_TTL_MS,
    url: cleanUrl
  };
  await chrome.storage.local.set({ [key]: payload });
  debugState("writeUrlCache", { key, expiresAt: payload.expiresAt });
};

export const readUrlCache = async (url) => {
  const cleanUrl = normalizeUrlForCache(url);
  if (!cleanUrl) return null;
  const key = urlCacheKey(cleanUrl);
  const data = await chrome.storage.local.get([key]);
  const entry = data[key];
  if (!entry || typeof entry !== "object") return null;
  if (!entry.expiresAt || entry.expiresAt < Date.now()) {
    await chrome.storage.local.remove([key]).catch(() => {});
    debugState("readUrlCache:expired", { key });
    return null;
  }
  return entry;
};

export const clearUrlCache = async (url) => {
  const cleanUrl = normalizeUrlForCache(url);
  if (!cleanUrl) return;
  await chrome.storage.local.remove([urlCacheKey(cleanUrl)]);
};

export const sweepExpiredUrlCache = async () => {
  const all = await chrome.storage.local.get(null);
  const expiredKeys = [];
  const now = Date.now();
  for (const [key, value] of Object.entries(all)) {
    if (!key.startsWith(URL_CACHE_PREFIX)) continue;
    if (!value || typeof value !== "object") continue;
    if (!value.expiresAt || value.expiresAt < now) expiredKeys.push(key);
  }
  if (expiredKeys.length) {
    await chrome.storage.local.remove(expiredKeys);
    debugState("sweepExpiredUrlCache", { removed: expiredKeys.length });
  }
};
