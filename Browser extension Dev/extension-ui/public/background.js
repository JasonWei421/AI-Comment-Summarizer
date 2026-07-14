import { STORAGE_KEYS, urlsRunEquivalent } from "./constants/storageKeys.js";
import { ERROR_CODES } from "./constants/errorCodes.js";
import {
  BACKEND_BASE_URL,
  MIN_BASIC_COMMENTS,
  MIN_DEEP_COMMENTS,
  REVIEW_PLATFORM_KEYS,
  MAX_CONCURRENT_ANALYSES
} from "./constants/analysisConfig.js";
import {
  isInternalBrowserPage,
  generateTaskId,
  generateSessionId,
  estimatePayloadBytes,
  buildBehaviorRadarFromLLM,
  buildStorageSafeInsights
} from "./analysis/analysisHelpers.js";
import {
  notifyUiStateChanged,
  safeSetAnalysisStateForSession,
  claimSessionOwnership,
  setInvalidPageErrorState,
  readTabSnapshot,
  clearTabSnapshot,
  writeTabSnapshotPartial,
  writeUrlCache,
  readUrlCache,
  clearUrlCache,
  sweepExpiredUrlCache
} from "./analysis/analysisState.js";
import {
  grabPageDOM,
  inspectLoadedComments,
  showPageToast,
  ensureKeepAlivePort,
  releaseKeepAlivePort
} from "./analysis/pageBridge.js";
import { normalizeComments } from "./comments/commentUtils.js";
import { rankAndExtractGoldenComments } from "./comments/commentRanking.js";

// ----------------------------------------------------
// Per-tab run registry
//
// Each active analysis owns a row in this map keyed by the tab it runs in.
// Cross-tab analyses are fully independent: cancelling/finishing one never
// touches another. The popup reads each tab's snapshot from
// `tab:<tabId>:*` storage independently as well.
//
// RunCtx shape: {
//   controller:  AbortController,    // for `/api/analyze` cancellation
//   requestId:   number,             // monotonic per-tab; old runs detect
//                                    // they've been superseded after awaits
//   taskId:      string,             // backend-side task id for /api/cancel
//   sessionId:   string,             // identifies this run in storage writes
//   url:         string,             // page url being analyzed
//   mode:        "basic" | "deep_comments",
//   slotAcquired: boolean            // whether the concurrency semaphore has
//                                    // a slot reserved for this run
// }
// ----------------------------------------------------
const activeRuns = new Map();
let _requestIdSeq = 0;
const nextRequestId = () => ++_requestIdSeq;

const getRun = (tabId) => (tabId ? activeRuns.get(tabId) : null) || null;

const isCurrentRun = (tabId, ctx) => {
  if (!tabId || !ctx) return false;
  const cur = activeRuns.get(tabId);
  return !!cur && cur.requestId === ctx.requestId;
};

const keepAlivePorts = new Map();

// ----------------------------------------------------
// Toolbar-icon badge — per-tab analysis status indicator
//
// Background.js historically only nudged users via a transient bottom-right
// page toast. That toast is easy to miss (corner of viewport, far from
// where users look) and disappears in 4s. The badge is rendered directly
// on the extension's toolbar icon, exactly where users go to interact with
// the extension, and stays until the user opens the popup or a sensible
// auto-clear timer fires.
//
// State:
//   "in_progress" → "…" on blue
//   "complete"    → "✓" on green
//   "error"       → "!" on red
// Badges are "sticky" — they persist until one of:
//   1. user opens the popup (POPUP_OPENED message → clearStatusBadge)
//   2. user navigates to a new URL on the same tab (URL-change handler)
//   3. a new analysis starts on the same tab (setStatusBadge replaces)
//   4. the tab closes (badge goes with it)
// Auto-clear timers were tried earlier and removed — a 30s timeout fired
// before users came back from reading the page or stepping away briefly,
// so they'd return and the "you have results" signal was already gone.
// All badge operations are tab-scoped — running analyses on tab A do not
// touch tab B's badge.
// ----------------------------------------------------
const BADGE_PRESETS = {
  in_progress: { text: "…", bg: "#2563eb" },
  complete:    { text: "✓", bg: "#16a34a" },
  error:       { text: "!", bg: "#dc2626" }
};

async function setStatusBadge(tabId, statusKey) {
  if (!tabId) return;
  const preset = BADGE_PRESETS[statusKey];
  if (!preset) return;

  try {
    await chrome.action.setBadgeText({ tabId, text: preset.text });
    await chrome.action.setBadgeBackgroundColor({ tabId, color: preset.bg });
    // setBadgeTextColor is MV3+ and may not exist on older Chromium; ignore
    // failures rather than crashing the analysis flow over a cosmetic call.
    if (chrome.action.setBadgeTextColor) {
      await chrome.action.setBadgeTextColor({ tabId, color: "#ffffff" }).catch(() => {});
    }
  } catch (err) {
    // Tab may have been closed between scheduling and execution — that's
    // fine, the badge is gone with the tab.
    console.warn("[badge] setStatusBadge failed", { tabId, statusKey, err: err?.message });
  }
}

async function clearStatusBadge(tabId) {
  if (!tabId) return;
  try {
    await chrome.action.setBadgeText({ tabId, text: "" });
  } catch (err) {
    console.warn("[badge] clearStatusBadge failed", { tabId, err: err?.message });
  }
}

// ----------------------------------------------------
// Concurrency semaphore
//
// Bounds how many `/api/analyze` requests may be in flight at once. Excess
// runs queue and surface a "queued" status in the popup until a slot frees.
// The signal-aware acquire() lets a queued run cancel cleanly without
// leaving a leaked slot.
// ----------------------------------------------------
class Semaphore {
  constructor(max) {
    this.max = Math.max(1, Number(max) || 1);
    this.active = 0;
    this.queue = [];
  }

  acquire(signal) {
    if (signal?.aborted) {
      return Promise.reject(new DOMException("Aborted", "AbortError"));
    }
    if (this.active < this.max) {
      this.active += 1;
      return Promise.resolve();
    }
    return new Promise((resolve, reject) => {
      const entry = { resolve, reject, signal };
      const onAbort = () => {
        const idx = this.queue.indexOf(entry);
        if (idx !== -1) this.queue.splice(idx, 1);
        reject(new DOMException("Aborted", "AbortError"));
      };
      entry.cleanup = () => {
        if (signal) signal.removeEventListener("abort", onAbort);
      };
      if (signal) signal.addEventListener("abort", onAbort, { once: true });
      this.queue.push(entry);
    });
  }

  release() {
    const next = this.queue.shift();
    if (next) {
      next.cleanup?.();
      next.resolve();
      // active stays the same — the released slot is immediately taken by
      // the next waiter. Only when the queue is empty does active drop.
      return;
    }
    this.active = Math.max(0, this.active - 1);
  }

  get pending() {
    return this.queue.length;
  }
}

const analyzeSemaphore = new Semaphore(MAX_CONCURRENT_ANALYSES);
console.log("[background] concurrency limit", { max: MAX_CONCURRENT_ANALYSES });

const FALLBACK_DEDICATED_BACKEND_PARSER_PLATFORMS = new Set([
  "amazon_reviews",
  "booking_reviews",
  "google_reviews",
  "bilibili",
  "youtube",
  "x",
  "tiktok"
]);

const debugLog = (stage, payload = {}) => {
  console.debug(`[background][${stage}]`, payload);
};

const createProgressTracker = (tabId, sessionId, taskId) => {
  let timer = null;
  let currentProgress = 0;
  let currentStep = "";
  let currentDetail = "";
  let currentPageUrl = "";
  let currentLoadedCount = 0;
  let currentBackendCount = 0;
  let currentWarning = "";

  const stop = () => {
    if (timer) {
      clearInterval(timer);
      timer = null;
    }
  };

  const sync = async ({
    progress,
    step = currentStep,
    detail = currentDetail,
    pageUrl = currentPageUrl,
    loadedCount = currentLoadedCount,
    backendCount = currentBackendCount,
    warning = currentWarning
  }) => {
    currentProgress = progress;
    currentStep = step;
    currentDetail = detail;
    currentPageUrl = pageUrl;
    currentLoadedCount = loadedCount;
    currentBackendCount = backendCount;
    currentWarning = warning;

    await safeSetAnalysisStateForSession(
      tabId,
      sessionId,
      {
        [STORAGE_KEYS.status]: "loading",
        [STORAGE_KEYS.pageUrl]: currentPageUrl,
        [STORAGE_KEYS.step]: currentStep,
        [STORAGE_KEYS.detail]: currentDetail,
        [STORAGE_KEYS.progress]: currentProgress,
        [STORAGE_KEYS.loadedCount]: currentLoadedCount,
        [STORAGE_KEYS.backendCount]: currentBackendCount,
        [STORAGE_KEYS.warning]: currentWarning,
        [STORAGE_KEYS.taskId]: taskId
      },
      { status: "loading", sessionId, taskId }
    );
  };

  const startRamp = ({
    from = currentProgress,
    to,
    step = currentStep,
    detail = currentDetail,
    intervalMs = 1800,
    increment = 2,
    pageUrl = currentPageUrl,
    loadedCount = currentLoadedCount,
    backendCount = currentBackendCount,
    warning = currentWarning
  }) => {
    stop();
    currentProgress = from;
    currentStep = step;
    currentDetail = detail;
    currentPageUrl = pageUrl;
    currentLoadedCount = loadedCount;
    currentBackendCount = backendCount;
    currentWarning = warning;

    timer = setInterval(async () => {
      if (currentProgress >= to) {
        stop();
        return;
      }

      currentProgress = Math.min(to, currentProgress + increment);
      try {
        await sync({
          progress: currentProgress,
          step: currentStep,
          detail: currentDetail,
          pageUrl: currentPageUrl,
          loadedCount: currentLoadedCount,
          backendCount: currentBackendCount,
          warning: currentWarning
        });
      } catch (error) {
        console.warn("[background] progress tracker sync failed", {
          sessionId,
          taskId,
          message: error?.message || String(error)
        });
      }
    }, intervalMs);
  };

  return { sync, startRamp, stop };
};

const createTimedStageRunner = (applyStage) => {
  let timers = [];
  let repeatInterval = null;

  const stop = () => {
    for (const timer of timers) {
      clearTimeout(timer);
    }
    timers = [];
    if (repeatInterval) {
      clearInterval(repeatInterval);
      repeatInterval = null;
    }
  };

  const start = (stages = [], { repeatLastEveryMs = 0 } = {}) => {
    stop();
    timers = stages.map(({ delayMs, ...stage }) =>
      setTimeout(() => {
        void applyStage(stage);
      }, delayMs)
    );

    // Keep firing the last stage every `repeatLastEveryMs` after the
    // initial schedule finishes. Two reasons:
    //   1. MV3 service workers get evicted after ~30s of JS idle time.
    //      Long fetches (Apify deep mode, 3+ min) outlive the idle
    //      window — the SW dies, the fetch goes nowhere, and storage
    //      stays at whatever the final scripted stage wrote.
    //   2. Each repeat is a storage write, which bumps
    //      STORAGE_KEYS.updatedAt. The popup uses that timestamp to
    //      detect "SW silently died" and trigger cache-based recovery
    //      (see App.vue:loadSavedAnalysisState).
    // The visible step/progress doesn't change between repeats, so the
    // user sees no flicker — the heartbeat is invisible UX-wise.
    if (repeatLastEveryMs > 0 && stages.length > 0) {
      const lastStage = stages[stages.length - 1];
      const { delayMs: lastDelayMs, ...lastStagePayload } = lastStage;
      const lastDelay = lastDelayMs || 0;
      const startRepeat = setTimeout(() => {
        repeatInterval = setInterval(() => {
          void applyStage(lastStagePayload);
        }, repeatLastEveryMs);
      }, lastDelay + repeatLastEveryMs);
      timers.push(startRepeat);
    }
  };

  return { start, stop };
};

const summarizeHtmlMarkers = (html = "") => {
  const safeHtml = typeof html === "string" ? html : "";
  const countMatches = (pattern) => (safeHtml.match(pattern) || []).length;

  return {
    bytes: safeHtml.length,
    hasYtdThread: /ytd-comment-thread-renderer/i.test(safeHtml),
    hasYtdViewModel: /ytd-comment-view-model/i.test(safeHtml),
    hasYtdCommentRenderer: /ytd-comment-renderer/i.test(safeHtml),
    hasContentText: /content-text/i.test(safeHtml),
    hasYtAttributedString: /yt-attributed-string/i.test(safeHtml),
    hasYtInitialData: /ytInitialData/i.test(safeHtml),
    ytdThreadCount: countMatches(/ytd-comment-thread-renderer/gi),
    ytdViewModelCount: countMatches(/ytd-comment-view-model/gi),
    ytdCommentRendererCount: countMatches(/ytd-comment-renderer/gi),
    contentTextCount: countMatches(/content-text/gi),
    ytAttributedStringCount: countMatches(/yt-attributed-string/gi)
  };
};

const isYouTubePlatform = (platform) =>
  String(platform || "").toLowerCase() === "youtube";

const normalizePlatformKey = (value = "") =>
  String(value || "")
    .replace(/\s+/g, "_")
    .trim()
    .toLowerCase();

const isReviewPlatformKey = (platform = "") =>
  REVIEW_PLATFORM_KEYS.has(normalizePlatformKey(platform));

const getPlatformItemNoun = (platform = "") =>
  isReviewPlatformKey(platform) ? "reviews" : "comments";

const readBackendLoadedCount = (diagnostic, normalizedCount = 0) => {
  const candidates = [
    Number(diagnostic?.loaded_comment_count || 0),
    Number(diagnostic?.usable_comment_count || 0),
    Number(diagnostic?.sanitized_comment_count || 0),
    Number(normalizedCount || 0)
  ].filter((value) => Number.isFinite(value) && value > 0);

  if (candidates.length > 0) {
    return Math.max(...candidates);
  }

  return 0;
};

const allowsDeepWithoutLoadedCommentGate = (profileOrDiagnostic = null) => {
  return Boolean(
    profileOrDiagnostic?.allows_deep_without_loaded_comment_gate ||
    profileOrDiagnostic?.has_specialized_apify_route
  );
};

const buildBackendAnalysisAvailability = (backendLoadedCount = 0, options = {}) => {
  const loadedCount = Number(backendLoadedCount || 0);
  const deepCountGateBypassed = Boolean(options.deepCountGateBypassed);
  const deepEnabled = deepCountGateBypassed ? loadedCount > 0 : loadedCount > MIN_DEEP_COMMENTS;

  return {
    canAnalyze: loadedCount > 0,
    baseEnabled: loadedCount > 0,
    deepEnabled,
    loadedCount,
    reason:
      loadedCount <= 0
        ? "No comments were detected by the backend."
        : !deepCountGateBypassed && loadedCount <= MIN_DEEP_COMMENTS
          ? `Deep Analysis requires more than ${MIN_DEEP_COMMENTS} backend-verified comments.`
          : ""
  };
};

const fetchBackendPlatformProfile = async (pageUrl) => {
  if (!pageUrl) return null;

  try {
    const params = new URLSearchParams({ page_url: pageUrl });
    const response = await fetch(`${BACKEND_BASE_URL}/api/platform-profile?${params.toString()}`);
    if (!response.ok) {
      throw new Error(`platform profile request failed with status ${response.status}`);
    }

    const data = await response.json().catch(() => null);
    debugLog("backendPlatformProfile", { pageUrl, profile: data });
    return data;
  } catch (error) {
    console.warn("[background] failed to fetch backend platform profile", {
      pageUrl,
      message: error?.message || String(error)
    });
    return null;
  }
};

// ----------------------------------------------------
// Cancel Helpers
// ----------------------------------------------------
const notifyBackendCancel = async (taskId) => {
  if (!taskId) return;

  try {
    const response = await fetch(`${BACKEND_BASE_URL}/api/cancel`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ task_id: taskId })
    });

    const data = await response.json().catch(() => ({}));
    console.log("[background] cancel response:", data);
  } catch (error) {
    console.warn("Failed to notify backend cancellation:", error);
  }
};

/**
 * Cancel the analysis currently running on `tabId`. Cross-tab runs are
 * NEVER touched.
 *
 * Two execution paths:
 *
 *   HOT — `activeRuns.get(tabId)` returns a ctx: we abort the in-memory
 *         AbortController, write a "cancelled" snapshot, POST
 *         /api/cancel using ctx.taskId.
 *
 *   COLD — `activeRuns` has no entry for this tab, but the caller
 *          supplies `fallbackTaskId` (the popup gets this from its
 *          stored snapshot). This is the MV3 service-worker-restart
 *          case: deep analysis can run 60–120s on the backend; Chrome
 *          evicts the SW because there's no live JS work in the
 *          service worker context (the awaited fetch is suspended);
 *          when the popup wakes the SW up to cancel, `activeRuns` is
 *          empty. Pre-fix this path returned early and the popup
 *          stayed in "Cancelling..." forever. We now still POST
 *          /api/cancel using the popup-supplied taskId and write a
 *          cancelled snapshot so the UI unblocks.
 *
 * `updateUi=true` writes a "cancelled" snapshot into the tab so the popup
 * flips from "loading" to "cancelled". `preserveResult=true` keeps the
 * previously-rendered result (if any) so the popup doesn't blank out on
 * cancel — useful when the user cancels a deep-analysis re-run after a
 * basic-analysis result was already visible.
 */
const cancelRun = async (tabId, {
  updateUi = true,
  preserveResult = true,
  fallbackTaskId = "",
  fallbackSessionId = "",
  fallbackUrl = ""
} = {}) => {
  if (!tabId) {
    debugLog("cancelRun:missingTabId");
    return;
  }

  const ctx = activeRuns.get(tabId);

  // Resolve the identifiers we'll use for backend cancel + snapshot.
  // Prefer the in-memory ctx (most accurate) and fall back to whatever
  // the popup forwarded in its CANCEL_ANALYSIS message.
  const taskId = ctx?.taskId || fallbackTaskId || "";
  const sessionId = ctx?.sessionId || fallbackSessionId || "";
  const runUrl = ctx?.url || fallbackUrl || "";

  if (!ctx && !taskId) {
    // Nothing to cancel — no in-memory run AND no fallback id from
    // the popup. This is a genuinely stale invocation (e.g. a
    // navigation listener firing after the run already finished).
    debugLog("cancelRun:noActiveRunForTab", { tabId });
    return;
  }

  debugLog("cancelRun:start", {
    tabId,
    taskId,
    sessionId,
    requestId: ctx?.requestId,
    path: ctx ? "hot" : "cold_sw_restart",
    updateUi,
    preserveResult
  });

  // Hot path bookkeeping: drop the registry entry FIRST so any
  // in-flight progress timer that looks up activeRuns sees the run is
  // gone and exits its safeSet write.
  if (ctx) {
    activeRuns.delete(tabId);
    try {
      ctx.controller.abort();
    } catch (e) {
      console.warn("[background] abort failed:", e);
    }
  }

  // If this run was sitting in the semaphore queue (or had acquired a
  // slot), the abort propagates through `signal` for queued waiters; for
  // already-acquired slots, performAnalysis's finally block releases.
  // Nothing to do here for the slot.

  if (updateUi) {
    let existing = await readTabSnapshot(tabId);
    if (!existing) existing = {};

    const cancelledPartial = {
      [STORAGE_KEYS.status]: "cancelled",
      [STORAGE_KEYS.result]: preserveResult ? (existing[STORAGE_KEYS.result] || null) : null,
      [STORAGE_KEYS.error]: "",
      [STORAGE_KEYS.errorCode]: "",
      [STORAGE_KEYS.pageUrl]: existing[STORAGE_KEYS.pageUrl] || runUrl || "",
      [STORAGE_KEYS.step]: "Analysis cancelled",
      [STORAGE_KEYS.detail]: "The current analysis task was cancelled.",
      [STORAGE_KEYS.progress]: 0,
      [STORAGE_KEYS.count]: 0,
      [STORAGE_KEYS.loadedCount]: existing[STORAGE_KEYS.loadedCount] || 0,
      [STORAGE_KEYS.backendCount]: existing[STORAGE_KEYS.backendCount] || 0,
      [STORAGE_KEYS.warning]: existing[STORAGE_KEYS.warning] || "",
      [STORAGE_KEYS.sessionId]: sessionId,
      [STORAGE_KEYS.taskId]: taskId
    };

    // writeTabSnapshotPartial bypasses the session-staleness check — it
    // must, because this very run is the one being cancelled and no other
    // run owns the tab right now (we just removed it from activeRuns).
    await writeTabSnapshotPartial(tabId, cancelledPartial);

    try {
      chrome.runtime.sendMessage(
        {
          action: "ANALYSIS_STATE_UPDATED",
          tabId,
          status: "cancelled",
          sessionId,
          taskId
        },
        () => {
          void chrome.runtime?.lastError;
        }
      );
    } catch {
      // popup may be closed
    }
  }

  if (taskId) {
    await notifyBackendCancel(taskId);
  }

  // Clear the toolbar-icon "in_progress" badge that was set when the run
  // started. Otherwise the "…" badge would linger after a cancel and
  // suggest analysis is still active.
  await clearStatusBadge(tabId);

  debugLog("cancelRun:done", {
    tabId,
    cancelledTaskId: taskId,
    cancelledSessionId: sessionId,
    path: ctx ? "hot" : "cold_sw_restart"
  });
};

// ----------------------------------------------------
// Tab lifecycle: archive / clear per-tab snapshots
//
// Each analysis writes its state under `tab:<tabId>:*`. These listeners
// decide what happens to that snapshot when the tab itself goes away or
// navigates:
//   - Tab closed:          archive snapshot to urlCache (30-min TTL), clear tab.
//   - URL change (real):   cancel run for that tab, archive old URL's
//                          state, clear tab so the new URL starts fresh.
//   - SPA route change:    same as real navigation.
// ----------------------------------------------------

const _lastKnownUrlByTab = new Map();

// Service workers can sleep and wake; when they wake, our in-memory map of
// tabId -> URL is empty. Repopulate eagerly so the very first navigation /
// close after wake still has a known archive URL. Best-effort: failures here
// just mean the next navigation has no archive URL (snapshot is still
// cleared, just not cached for reopen).
const _seedKnownUrls = async () => {
  try {
    const tabs = await chrome.tabs.query({});
    for (const tab of tabs) {
      if (typeof tab?.url === "string" && tab.id) {
        _lastKnownUrlByTab.set(tab.id, tab.url);
      }
    }
    debugLog("seedKnownUrls", { count: _lastKnownUrlByTab.size });
  } catch (error) {
    console.warn("[background] Failed to seed known URLs", {
      message: error?.message || String(error)
    });
  }
};
void _seedKnownUrls();

const archiveAndClearTabState = async (tabId, archiveUrl) => {
  if (!tabId) return;
  try {
    const snapshot = await readTabSnapshot(tabId);
    if (snapshot && archiveUrl) {
      // Only cache snapshots that actually carry an analysis result. Idle /
      // empty snapshots aren't worth restoring and would just clutter the
      // cache namespace.
      const status = snapshot[STORAGE_KEYS.status];
      const hasResult = !!snapshot[STORAGE_KEYS.result];
      const worthCaching =
        hasResult ||
        status === "error" ||
        status === "cancelled";
      if (worthCaching) {
        await writeUrlCache(archiveUrl, snapshot);
      }
    }
  } catch (error) {
    console.warn("[background] Failed to archive tab snapshot.", {
      tabId,
      archiveUrl,
      message: error?.message || String(error)
    });
  }
  await clearTabSnapshot(tabId);
  _lastKnownUrlByTab.delete(tabId);
};

chrome.tabs.onRemoved.addListener(async (tabId) => {
  const archiveUrl = _lastKnownUrlByTab.get(tabId) || "";
  debugLog("tabs.onRemoved", { tabId, archiveUrl });

  // If a run is registered for THIS tab, abort it — there's no UI to
  // receive the result anymore. Other tabs' runs are untouched.
  if (activeRuns.has(tabId)) {
    try {
      await cancelRun(tabId, { updateUi: false, preserveResult: false });
    } catch (error) {
      console.warn("[background] cancelRun on tab close failed", {
        tabId,
        message: error?.message || String(error)
      });
    }
  }

  await archiveAndClearTabState(tabId, archiveUrl);
  clearAutoStartGuardForTab(tabId);
});

chrome.tabs.onUpdated.addListener(async (tabId, changeInfo, tab) => {
  // We only care when the URL changes. Title / favicon / status updates are
  // not navigation events.
  const newUrl = typeof changeInfo?.url === "string" ? changeInfo.url : "";
  const knownUrl = _lastKnownUrlByTab.get(tabId) || "";
  const tabUrl = typeof tab?.url === "string" ? tab.url : "";

  if (!newUrl) {
    // Track any URL we observe so future archive operations have somewhere
    // to send the snapshot.
    if (tabUrl && tabUrl !== knownUrl) _lastKnownUrlByTab.set(tabId, tabUrl);
    return;
  }
  if (newUrl === knownUrl) return;

  // Run-equivalent navigation (e.g. BestBuy "see all reviews" jumping from
  // /product/<slug>/<sku>#tabbed-customerreviews to
  // /product/<slug>/<sku>/sku/<num>/reviews) targets the same comment corpus.
  // Tearing down and re-running would cancel a near-finished analysis only to
  // duplicate the work — so we just refresh the URL pointer and let the
  // in-flight task finish. Cross-document navigation in Chrome can drop the
  // per-tab action badge even when we don't explicitly clear it, so re-stamp
  // the "in_progress" indicator if a run is still alive on this tab.
  if (urlsRunEquivalent(newUrl, knownUrl)) {
    debugLog("tabs.onUpdated:runEquivalent", { tabId, oldUrl: knownUrl, newUrl });
    _lastKnownUrlByTab.set(tabId, newUrl);
    if (activeRuns.has(tabId)) setStatusBadge(tabId, "in_progress");
    return;
  }

  debugLog("tabs.onUpdated:urlChange", { tabId, oldUrl: knownUrl, newUrl });

  // Cancel only the run for THIS tab — the user has clearly navigated away
  // and the in-flight analysis is for the old URL. Runs on other tabs are
  // unaffected.
  if (activeRuns.has(tabId) && knownUrl) {
    try {
      await cancelRun(tabId, { updateUi: true, preserveResult: true });
    } catch (error) {
      console.warn("[background] cancelRun on URL change failed", {
        tabId,
        message: error?.message || String(error)
      });
    }
  }

  // Clear the toolbar badge on URL change regardless of whether there was
  // an active run. After a completed analysis the run is already gone from
  // activeRuns, so cancelRun above wouldn't fire — but a stale "✓" badge
  // hanging on the icon while the user is now reading a different page
  // would mislead. New auto-triggered runs (if the new URL qualifies) will
  // immediately put the "…" badge back.
  await clearStatusBadge(tabId);

  await archiveAndClearTabState(tabId, knownUrl);
  // Drop the old URL's guard so a new analysis on the new URL isn't
  // blocked by the stale debounce slot.
  if (knownUrl) clearAutoStartGuardForUrl(tabId, knownUrl);
  _lastKnownUrlByTab.set(tabId, newUrl);
});

// SPA route changes (YouTube next-video, Reddit comment view, etc.) don't
// fire chrome.tabs.onUpdated with a new URL. They go through the History API
// and surface as webNavigation events instead.
if (chrome.webNavigation?.onHistoryStateUpdated) {
  chrome.webNavigation.onHistoryStateUpdated.addListener(async (details) => {
    if (!details || details.frameId !== 0) return;
    const tabId = details.tabId;
    const newUrl = details.url || "";
    const knownUrl = _lastKnownUrlByTab.get(tabId) || "";
    if (!newUrl || newUrl === knownUrl) return;

    // Same run-equivalence shortcut as tabs.onUpdated above: SPA route
    // changes that map to the same comment corpus (BestBuy review tab,
    // tracking-param swaps, fragment toggles) shouldn't cancel an
    // in-flight analysis. Re-stamp the badge in case the navigation cleared
    // the toolbar indicator out from under an active run.
    if (urlsRunEquivalent(newUrl, knownUrl)) {
      debugLog("webNavigation.runEquivalent", { tabId, oldUrl: knownUrl, newUrl });
      _lastKnownUrlByTab.set(tabId, newUrl);
      if (activeRuns.has(tabId)) setStatusBadge(tabId, "in_progress");
      return;
    }

    debugLog("webNavigation.historyStateUpdated", {
      tabId,
      oldUrl: knownUrl,
      newUrl
    });

    if (activeRuns.has(tabId) && knownUrl) {
      try {
        await cancelRun(tabId, { updateUi: true, preserveResult: true });
      } catch (error) {
        console.warn("[background] cancelRun on SPA navigation failed", {
          tabId,
          message: error?.message || String(error)
        });
      }
    }

    await archiveAndClearTabState(tabId, knownUrl);
    if (knownUrl) clearAutoStartGuardForUrl(tabId, knownUrl);
    _lastKnownUrlByTab.set(tabId, newUrl);
  });
}

// ----------------------------------------------------
// Context menu
// ----------------------------------------------------
chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({
      id: "analyze-current-page",
      title: "Deeply analyze comments on this page",
      contexts: ["page"]
    });
  });
  // Best-effort URL-cache GC at install/update time. We don't await — there's
  // nothing the install handler needs to do with the result.
  void sweepExpiredUrlCache().catch(() => {});
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId !== "analyze-current-page") return;

  const pageUrl = tab?.url || "";
  const tabId = tab?.id ?? null;

  if (isInternalBrowserPage(pageUrl)) {
    if (tabId) await setInvalidPageErrorState(tabId);
    await showPageToast(
      tabId,
      "Cannot analyze internal browser pages. Please open a valid webpage.",
      "error"
    );
    return;
  }

  performAnalysis(pageUrl, {
    mode: "basic",
    fetchComments: false,
    tabId
  });
});

chrome.runtime.onConnect.addListener((port) => {
  if (port.name !== "analysis-keepalive") return;

  const tabId = port.sender?.tab?.id;
  if (!tabId) {
    try {
      port.disconnect();
    } catch {
      // ignore
    }
    return;
  }

  keepAlivePorts.set(tabId, port);

  port.onMessage.addListener(() => {
    // Heartbeat messages intentionally ignored.
  });

  port.onDisconnect.addListener(() => {
    const current = keepAlivePorts.get(tabId);
    if (current === port) {
      keepAlivePorts.delete(tabId);
    }
  });
});

// ----------------------------------------------------
// Message listener
// ----------------------------------------------------
chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  (async () => {
    try {
      debugLog("runtimeMessage", {
        action: message?.action,
        url: message?.url || "",
        senderTabId: sender?.tab?.id || null
      });
      if (message.action === "START_ANALYSIS" && message.url) {
        // Prefer the popup-supplied tabId. Falling back to chrome.tabs.query
        // is racy: the user may have switched tabs between clicking the
        // button and the message arriving here, so the "active" tab is no
        // longer the tab the popup is logically attached to.
        let currentTabId = message.tabId ?? sender?.tab?.id ?? null;
        if (!currentTabId) {
          const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
          currentTabId = tabs[0]?.id || null;
        }

        if (isInternalBrowserPage(message.url)) {
          if (currentTabId) await setInvalidPageErrorState(currentTabId);
          sendResponse({ status: "error", message: "Invalid page url" });
          return;
        }

        sendResponse({ status: "received", action: "START_ANALYSIS" });

        void performAnalysis(message.url, {
          mode: message.mode || "basic",
          fetchComments: Boolean(message.fetchComments),
          tabId: currentTabId
        });
        return;
      }

      if (message.action === "START_DEEP_ANALYSIS" && message.url) {
        let currentTabId = message.tabId ?? sender?.tab?.id ?? null;
        if (!currentTabId) {
          const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
          currentTabId = tabs[0]?.id || null;
        }

        if (isInternalBrowserPage(message.url)) {
          if (currentTabId) await setInvalidPageErrorState(currentTabId);
          sendResponse({ status: "error", message: "Invalid page url" });
          return;
        }

        sendResponse({ status: "received", action: "START_DEEP_ANALYSIS" });

        void performAnalysis(message.url, {
          mode: message.mode || "deep_comments",
          fetchComments: message.fetchComments !== false,
          tabId: currentTabId
        });
        return;
      }

      if (message.action === "POPUP_OPENED") {
        // The popup mounted. Clear the toolbar badge for "completed" /
        // "error" states (the user has now acknowledged them by opening
        // the popup) but leave it intact while a run is still in flight —
        // the "…" badge is the user's at-a-glance signal that work is
        // happening, and replacing it would just confuse them.
        let forTabId = message.tabId ?? sender?.tab?.id ?? null;
        if (!forTabId) {
          try {
            const tabs = await chrome.tabs.query({
              active: true,
              currentWindow: true
            });
            forTabId = tabs[0]?.id ?? null;
          } catch {
            forTabId = null;
          }
        }
        if (forTabId && !activeRuns.has(forTabId)) {
          await clearStatusBadge(forTabId);
        }
        sendResponse({ status: "ack" });
        return;
      }

      if (message.action === "CANCEL_ANALYSIS") {
        // Prefer the popup-supplied tabId — it identifies the tab the user
        // is actually looking at, which is the only run we should cancel.
        let forTabId = message.tabId ?? sender?.tab?.id ?? null;
        if (!forTabId) {
          try {
            const tabs = await chrome.tabs.query({
              active: true,
              currentWindow: true
            });
            forTabId = tabs[0]?.id ?? null;
          } catch {
            forTabId = null;
          }
        }
        if (forTabId) {
          // Forward the popup's task identifiers as fallbacks so cancel
          // still works when MV3 has evicted the service worker
          // mid-deep-run and activeRuns is empty. The popup keeps these
          // values in its stored snapshot, so they survive any number
          // of SW restarts.
          await cancelRun(forTabId, {
            updateUi: true,
            preserveResult: true,
            fallbackTaskId: typeof message.taskId === "string" ? message.taskId : "",
            fallbackSessionId: typeof message.sessionId === "string" ? message.sessionId : "",
            fallbackUrl: typeof message.url === "string" ? message.url : ""
          });
        }
        sendResponse({ status: "cancelled" });
        return;
      }

      if (message.action === "CLEAR_ANALYSIS") {
        // The popup-supplied tabId / url tell us which namespaces to wipe.
        const clearTabId = message.tabId ?? sender?.tab?.id ?? null;
        const clearUrl = typeof message.url === "string" ? message.url : "";

        if (clearTabId) {
          // Cancel any in-flight run on this tab first so its progress
          // tracker stops trying to write back into the cleared snapshot.
          if (activeRuns.has(clearTabId)) {
            await cancelRun(clearTabId, {
              updateUi: false,
              preserveResult: false
            });
          }
          await clearTabSnapshot(clearTabId);
          // Also drop our in-memory URL pointer so a subsequent navigation
          // archive doesn't push the cleared state back into urlCache.
          _lastKnownUrlByTab.delete(clearTabId);
          // Drop AutoStart guard entries for this tab so the user can
          // immediately trigger a fresh analysis after clearing.
          clearAutoStartGuardForTab(clearTabId);
        }
        if (clearUrl) {
          await clearUrlCache(clearUrl);
        }
        sendResponse({ status: "cleared", clearTabId, clearUrl });
        return;
      }

      // Auto-start signal from the content-script comment detector. Decisions
      // and guards live in handleAutoStartSignal — keeping this branch thin
      // makes it easy to read alongside the manual START_ANALYSIS flow.
      if (message.action === "COMMENTS_DETECTED" && message.url) {
        sendResponse({ status: "received", action: "COMMENTS_DETECTED" });
        void handleAutoStartSignal({
          url: message.url,
          tabId: sender?.tab?.id ?? null,
          platform: message.platform || "",
          count: Number(message.count || 0)
        });
        return;
      }

      sendResponse({ status: "ignored" });
    } catch (error) {
      console.error("Message handler error:", error);
      sendResponse({
        status: "error",
        message: error.message || "Unknown message handling error"
      });
    }
  })();

  return true;
});

// ----------------------------------------------------
// Auto-start guard
//
// The content-script detector fires COMMENTS_DETECTED whenever it sees enough
// comment-shaped DOM nodes on a page that supports auto-start. This handler
// decides whether to actually launch performAnalysis. The rules:
//
//   1. Only fire if the tab has no active analysis right now (tab snapshot
//      status is missing, "idle", or refers to a *different* URL). This
//      prevents us from cancelling a manual run the user just clicked.
//   2. Honor user cancellation. If the snapshot says "cancelled" for this
//      URL, we stay quiet — the user explicitly opted out, and only a
//      manual click should bring it back.
//   3. Don't re-trigger if the tab already has a "done" / "error" snapshot
//      for the same URL. Re-running on every late-loading comment would be
//      wasteful.
//   4. Don't trigger if a non-expired URL TTL cache entry exists — the
//      popup is already showing that cached result and the user expects
//      it to stay (within the 30-minute window) rather than be silently
//      replaced by a fresh re-run.
//   5. Don't trigger if `activeRuns` already has an entry for this tab/URL
//      (the run started microseconds ago and the snapshot hasn't been
//      written yet). Avoids a self-cancel race where AutoStart fires its
//      own performAnalysis to take over a run it just spawned.
//   6. Don't fire on internal browser pages.
// ----------------------------------------------------

const _autoStartGuard = new Map();

// Drop guard entries for a tab that has been closed.
const clearAutoStartGuardForTab = (tabId) => {
  if (!tabId) return;
  const prefix = `${tabId}|`;
  for (const key of _autoStartGuard.keys()) {
    if (key.startsWith(prefix)) _autoStartGuard.delete(key);
  }
};

// Drop a single (tab, url) guard entry — used when the URL on a tab
// changes so the OLD url's debounce slot doesn't linger forever.
const clearAutoStartGuardForUrl = (tabId, url) => {
  if (!tabId || !url) return;
  _autoStartGuard.delete(`${tabId}|${url}`);
};

const handleAutoStartSignal = async ({ url, tabId, platform, count }) => {
  if (!url || !tabId) return;
  if (isInternalBrowserPage(url)) return;

  // Quick local guard: avoid re-entrancy if the same tab fires multiple
  // times in close succession (the content script de-dupes per-URL but a
  // SPA route change resets its guard, and we may briefly see two messages
  // before the tab snapshot reflects the new run).
  const guardKey = `${tabId}|${url}`;
  const lastFired = _autoStartGuard.get(guardKey) || 0;
  if (Date.now() - lastFired < 5000) {
    debugLog("autoStart:debounced", { tabId, url, lastFired });
    return;
  }

  // In-memory truth source: a run we just spawned but whose
  // `claimSessionOwnership` write hasn't landed yet. Reading only the
  // snapshot here would treat the tab as "idle" and cause AutoStart to
  // fire a duplicate performAnalysis that immediately self-cancels.
  // We use run-equivalence (not strict equality) so a run started on the
  // PDP URL covers a follow-up signal from the equivalent review-tab URL.
  const inMemoryRun = activeRuns.get(tabId);
  if (inMemoryRun && urlsRunEquivalent(inMemoryRun.url, url)) {
    debugLog("autoStart:inMemoryRunForSameUrl", {
      tabId,
      url,
      runUrl: inMemoryRun.url,
      taskId: inMemoryRun.taskId,
      sessionId: inMemoryRun.sessionId
    });
    return;
  }

  // Per-tab snapshot tells us whether we're already on this URL with some
  // recorded state. Compare via run-equivalence so a snapshot left over from
  // the PDP URL still suppresses a duplicate auto-start when the user
  // navigates to the dedicated review tab.
  const snapshot = await readTabSnapshot(tabId);
  const snapshotUrl = snapshot?.[STORAGE_KEYS.pageUrl] || "";
  const status = snapshot?.[STORAGE_KEYS.status] || "";

  const sameUrl = urlsRunEquivalent(snapshotUrl, url);
  const inFlight = status === "loading" || status === "cancelling";
  const userExplicitlyCancelled = sameUrl && status === "cancelled";
  const alreadyResolved = sameUrl && (status === "done" || status === "error");

  // URL TTL cache: if this URL was analyzed recently in another tab (or
  // this tab before close/reopen), the popup is rendering that cached
  // result. Re-running silently would erase the user's view of the
  // cached result with a fresh — and possibly worse — analysis. Skip.
  let hasFreshUrlCache = false;
  if (!inFlight && !sameUrl) {
    const cached = await readUrlCache(url);
    if (cached?.snapshot) {
      hasFreshUrlCache = true;
    }
  }

  debugLog("autoStart:evaluate", {
    tabId,
    url,
    platform,
    count,
    snapshotUrl,
    status,
    sameUrl,
    inFlight,
    userExplicitlyCancelled,
    alreadyResolved,
    hasFreshUrlCache
  });

  if (inFlight && sameUrl) return;       // already running for this URL
  if (userExplicitlyCancelled) return;   // respect user cancellation
  if (alreadyResolved) return;           // don't re-run completed analyses
  if (hasFreshUrlCache) return;          // popup is showing cached result

  // Note: cross-tab analyses now run independently (per-tab `activeRuns`
  // registry + concurrency semaphore), so auto-start no longer needs to
  // defer to "whatever is running on another tab". If the semaphore is
  // saturated the new run will simply queue and surface a "queued" state.

  _autoStartGuard.set(guardKey, Date.now());

  // Best-effort: if there's an analysis running for a *different* URL on
  // THIS tab, cancel it first (the user navigated, the old run is moot).
  // archiveAndClearTabState already runs from the navigation listener, but
  // auto-start may fire before navigation events on fast SPAs.
  if (inFlight && !sameUrl) {
    await cancelRun(tabId, { updateUi: true, preserveResult: true });
  }

  void performAnalysis(url, {
    mode: "basic",
    fetchComments: false,
    tabId,
    autoTriggered: true,
    detectorPlatform: platform || ""
  });
};

// ----------------------------------------------------
// Core analysis flow
// ----------------------------------------------------
async function performAnalysis(url, options = {}) {
  const {
    mode = "basic",
    fetchComments = false,
    tabId: rawTabId = null,
    // `autoTriggered` is `true` when the run was started by the navigation/
    // SPA-route auto-start path rather than a user clicking Analyze inside
    // the popup. It governs whether we surface a "started" page toast: the
    // popup is closed during auto-runs so a page toast is the only signal
    // the user has that something is happening.
    autoTriggered = false
  } = options;

  // We need a tabId for every storage write; fall back to chrome.tabs.query
  // for callers that don't supply one (e.g. context menu without a tab arg).
  let tabId = rawTabId;
  if (!tabId) {
    try {
      const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
      tabId = tabs[0]?.id ?? null;
    } catch {
      tabId = null;
    }
  }
  if (!tabId) {
    console.warn("[background] performAnalysis: no tabId available, aborting", { url, mode });
    return { status: "error", message: "No tab id available" };
  }

  // Same-tab takeover: if this tab already has a run in flight, cancel it
  // first so the new run owns the snapshot. Cross-tab runs are NEVER
  // touched — that's the whole point of the per-tab registry.
  if (activeRuns.has(tabId)) {
    await cancelRun(tabId, { updateUi: true, preserveResult: true });
  }

  const controller = new AbortController();
  const taskId = generateTaskId();
  const sessionId = generateSessionId();
  const requestId = nextRequestId();

  let slotAcquired = false;
  const ctx = {
    controller,
    requestId,
    taskId,
    sessionId,
    url,
    mode,
    get slotAcquired() { return slotAcquired; }
  };
  activeRuns.set(tabId, ctx);

  // Toolbar-icon badge fires NOW — before any await (semaphore queue,
  // preflight, etc.). The previous placement set the badge only after
  // preflight completed, which on busy pages was several seconds in.
  // During that gap the popup's progress bar was already running but
  // the toolbar icon stayed blank, so users glancing at Chrome's
  // toolbar saw nothing happening even though analysis was clearly
  // underway. Setting it early matches the popup's "we're working"
  // signal in time.
  setStatusBadge(tabId, "in_progress");

  // Identity check used after every await: if we're no longer the current
  // run for this tab (because a same-tab cancel/takeover happened while we
  // awaited), bail out without writing further state.
  const stillCurrent = (stage) => {
    if (isCurrentRun(tabId, ctx)) return true;
    debugLog("performAnalysis:supersededAt", { stage, tabId, requestId });
    return false;
  };

  // Remember which URL is being analyzed in this tab so the lifecycle hooks
  // know where to archive the snapshot when the tab closes / navigates.
  _lastKnownUrlByTab.set(tabId, url);

  const isDeepMode = mode === "deep_comments" || fetchComments;
  const analysisLabel = isDeepMode ? "Deep comment analysis" : "Page analysis";
  const progressTracker = createProgressTracker(tabId, sessionId, taskId);
  const backendWaitStages = createTimedStageRunner(async (stage) => {
    await progressTracker.sync(stage);
  });
  debugLog("performAnalysis:start", {
    url,
    mode,
    fetchComments,
    tabId,
    requestId,
    taskId,
    sessionId,
    isDeepMode,
    activeRuns: activeRuns.size,
    semaphoreActive: analyzeSemaphore.active,
    semaphorePending: analyzeSemaphore.pending
  });

  try {
    let rawHtml = null;
    let rawHtmlCaptureDiagnostics = null;
    let preflightWarning = "";
    let preflightDiagnostic = null;
    let backendPlatformProfile = null;
    let effectiveDetectedPlatform = "";

    if (tabId) {
      await ensureKeepAlivePort(tabId, keepAlivePorts);
    }

    await claimSessionOwnership({
      tabId,
      sessionId,
      taskId,
      pageUrl: url,
      status: "loading",
      step: mode === "basic" ? "Preparing request" : "Preparing deep analysis",
      detail: "Preparing analysis request...",
      progress: 3,
      count: 0,
      loadedCount: 0,
      backendCount: 0,
      warning: "",
      // Persist the requested mode so a popup that survives past SW
      // eviction can pick the right handler to re-trigger on recovery.
      mode: isDeepMode ? "deep_comments" : "basic"
    });
    await progressTracker.sync({
      progress: 3,
      step: mode === "basic" ? "Preparing request" : "Preparing deep analysis",
      detail: "Preparing analysis request...",
      pageUrl: url,
      loadedCount: 0,
      backendCount: 0,
      warning: ""
    });

    if (mode === "basic" && tabId) {
      if (!stillCurrent("before_basic_preflight")) return;

      await safeSetAnalysisStateForSession(
        tabId,
        sessionId,
        {
          [STORAGE_KEYS.status]: "loading",
          [STORAGE_KEYS.error]: "",
          [STORAGE_KEYS.errorCode]: "",
          [STORAGE_KEYS.pageUrl]: url,
          [STORAGE_KEYS.step]: "Inspecting current page",
          [STORAGE_KEYS.detail]: "Checking whether enough comments are loaded for Basic Analysis...",
          [STORAGE_KEYS.progress]: 8,
          [STORAGE_KEYS.count]: 0,
          [STORAGE_KEYS.loadedCount]: 0,
          [STORAGE_KEYS.backendCount]: 0,
          [STORAGE_KEYS.warning]: "",
          [STORAGE_KEYS.taskId]: taskId
        },
        { status: "loading", sessionId, taskId }
      );
      await progressTracker.sync({
        progress: 8,
        step: "Inspecting current page",
        detail: "Checking whether enough comments are loaded for Basic Analysis...",
        pageUrl: url,
        loadedCount: 0,
        backendCount: 0,
        warning: ""
      });

      [preflightDiagnostic, backendPlatformProfile] = await Promise.all([
        inspectLoadedComments(tabId),
        fetchBackendPlatformProfile(url)
      ]);
      preflightWarning = preflightDiagnostic?.message || "";

      console.log("[DEBUG][background_preflight]", {
        taskId,
        sessionId,
        url,
        mode,
        preflightDiagnostic,
        backendPlatformProfile
      });

      console.log("[DEBUG] using merged basic preflight rule");

      const estimatedLoadedComments = Number(preflightDiagnostic?.estimatedCount || 0);
      const preflightDetectedPlatform = normalizePlatformKey(preflightDiagnostic?.platform);
      const backendDetectedPlatform = normalizePlatformKey(
        backendPlatformProfile?.frontend_platform || backendPlatformProfile?.detected_platform
      );
      const detectedPlatform = backendDetectedPlatform || preflightDetectedPlatform;
      effectiveDetectedPlatform = detectedPlatform;
      const checkedSelectors = Array.isArray(preflightDiagnostic?.selectorsChecked)
        ? preflightDiagnostic.selectorsChecked
        : [];
      const isDedicatedParserPlatform =
        Boolean(backendPlatformProfile?.should_prefer_backend_verification) ||
        FALLBACK_DEDICATED_BACKEND_PARSER_PLATFORMS.has(detectedPlatform);
      const deepCountGateBypassed = allowsDeepWithoutLoadedCommentGate(backendPlatformProfile);
      const hasGenericStructureSignal =
        preflightDetectedPlatform === "generic" &&
        (
          Number(preflightDiagnostic?.debug?.structuredGroupCount || 0) > 0 ||
          Number(preflightDiagnostic?.debug?.totalMatchedNodes || 0) >= 8
        );
      const hasReviewWidgetSignal =
        preflightDetectedPlatform === "generic" &&
        Boolean(preflightDiagnostic?.debug?.reviewWidgetDetected);
      const isUnreliablePreflight =
        !preflightDiagnostic ||
        preflightDetectedPlatform === "unknown" ||
        checkedSelectors.length === 0 ||
        Boolean(preflightDiagnostic?.debug?.unreliableEstimate);
      const shouldLetBackendVerify =
        isUnreliablePreflight ||
        isDedicatedParserPlatform ||
        hasGenericStructureSignal ||
        hasReviewWidgetSignal;

      const canBackendVerifyPlatform = Boolean(shouldLetBackendVerify);
      const analysisAvailability = {
        canAnalyze: estimatedLoadedComments > 0 || canBackendVerifyPlatform,
        baseEnabled: estimatedLoadedComments > 0 || canBackendVerifyPlatform,
        deepEnabled: deepCountGateBypassed || estimatedLoadedComments > MIN_DEEP_COMMENTS,
        loadedCount: estimatedLoadedComments,
        reason:
          estimatedLoadedComments <= 0 && !canBackendVerifyPlatform
            ? "No comments are currently detected on this page."
            : !deepCountGateBypassed && estimatedLoadedComments <= MIN_DEEP_COMMENTS
              ? `Deep Analysis requires more than ${MIN_DEEP_COMMENTS} backend-verified comments.`
              : ""
      };

      await safeSetAnalysisStateForSession(
        tabId,
        sessionId,
        {
          [STORAGE_KEYS.analysisAvailability]: analysisAvailability,
          [STORAGE_KEYS.loadedCount]: estimatedLoadedComments,
          [STORAGE_KEYS.taskId]: taskId
        },
        { status: "loading", sessionId, taskId }
      );

      // Low-comment-count preflight nags used to surface as on-page toasts
      // ("Only X comments were found...", "page pre-check could not confidently
      // estimate...", etc.). These are now suppressed: the popup's sentiment
      // section already shows "Comments analyzed: N" once the backend
      // returns, which is the same information without the page popup. The
      // diagnostic state writes below are kept because they feed the
      // analysisAvailability / loadedCount state the popup uses for button
      // gating.
      if (
        preflightDiagnostic &&
        preflightDiagnostic.recommendedAction &&
        preflightDiagnostic.recommendedAction !== "ready" &&
        !isDedicatedParserPlatform &&
        !isUnreliablePreflight
      ) {
        await safeSetAnalysisStateForSession(
          tabId,
          sessionId,
          {
            [STORAGE_KEYS.warning]: preflightWarning,
            [STORAGE_KEYS.loadedCount]: estimatedLoadedComments,
            [STORAGE_KEYS.taskId]: taskId,
            [STORAGE_KEYS.analysisAvailability]: analysisAvailability
          },
          { status: "loading", sessionId, taskId }
        );
      }

      if (estimatedLoadedComments < MIN_BASIC_COMMENTS && isUnreliablePreflight) {
        const unreliablePreflightWarning =
          preflightWarning ||
          "The page pre-check could not confidently estimate how many comments are loaded on this page. Continuing analysis and letting the backend verify the true count.";

        await safeSetAnalysisStateForSession(
          tabId,
          sessionId,
          {
            [STORAGE_KEYS.warning]: unreliablePreflightWarning,
            [STORAGE_KEYS.loadedCount]: estimatedLoadedComments,
            [STORAGE_KEYS.taskId]: taskId,
            [STORAGE_KEYS.analysisAvailability]: analysisAvailability
          },
          { status: "loading", sessionId, taskId }
        );
      }

      // 非 dedicated parser 且预检可信：低数量只记录到状态里，不再弹窗
      if (estimatedLoadedComments < MIN_BASIC_COMMENTS && !shouldLetBackendVerify) {
        const lowCountWarning =
          estimatedLoadedComments > 0
            ? `Only ${estimatedLoadedComments} comments were found by the page pre-check. Basic Analysis will continue and let the backend verify the final comment count.`
            : "The page pre-check did not find comments. Basic Analysis will continue and let the backend verify the final comment count.";

        await safeSetAnalysisStateForSession(
          tabId,
          sessionId,
          {
            [STORAGE_KEYS.warning]: lowCountWarning,
            [STORAGE_KEYS.loadedCount]: estimatedLoadedComments,
            [STORAGE_KEYS.taskId]: taskId,
            [STORAGE_KEYS.analysisAvailability]: analysisAvailability
          },
          { status: "loading", sessionId, taskId }
        );
      }

      // dedicated parser / generic structure / review widget：交给后端验证
      if (estimatedLoadedComments < MIN_BASIC_COMMENTS && shouldLetBackendVerify && !isUnreliablePreflight) {
        const itemNoun = getPlatformItemNoun(detectedPlatform);
        const itemNounCapitalized = itemNoun.charAt(0).toUpperCase() + itemNoun.slice(1);
        const parserFallbackWarning = estimatedLoadedComments > 0
          ? (
              isDedicatedParserPlatform
                ? `Only ${estimatedLoadedComments} ${itemNoun} were confirmed by the page pre-check, but this platform has a dedicated backend parser. Continuing analysis and letting the backend verify the true ${itemNoun} count.`
                : `Only ${estimatedLoadedComments} comments were confirmed by the page pre-check, but the page shows a repeated comment structure. Continuing analysis and letting the backend generic parser verify the true count.`
            )
          : (
              isDedicatedParserPlatform
                ? `The page pre-check could not confidently count enough ${itemNoun}, but this platform has a dedicated backend parser. Continuing analysis and letting the backend verify the true ${itemNoun} count.`
                : (
                    hasReviewWidgetSignal
                      ? `${itemNounCapitalized} widget detected, but the ${itemNoun} cards may still be rendering. Continuing analysis and letting the backend verify the current DOM.`
                      : "The page pre-check could not confidently count enough comments, but the page shows a repeated comment structure. Continuing analysis and letting the backend generic parser verify the true count."
                  )
            );

        await safeSetAnalysisStateForSession(
          tabId,
          sessionId,
          {
            [STORAGE_KEYS.warning]: parserFallbackWarning,
            [STORAGE_KEYS.loadedCount]: estimatedLoadedComments,
            [STORAGE_KEYS.taskId]: taskId,
            [STORAGE_KEYS.analysisAvailability]: analysisAvailability
          },
          { status: "loading", sessionId, taskId }
        );
      } else if (
        estimatedLoadedComments >= MIN_BASIC_COMMENTS &&
        isDedicatedParserPlatform &&
        preflightDiagnostic &&
        preflightDiagnostic.recommendedAction &&
        preflightDiagnostic.recommendedAction !== "ready"
      ) {
        const itemNoun = getPlatformItemNoun(detectedPlatform);
        const softInfoMessage =
          preflightWarning ||
          `This platform may lazy-load ${itemNoun}. Continuing analysis and letting the backend verify the full count.`;

        await safeSetAnalysisStateForSession(
          tabId,
          sessionId,
          {
            [STORAGE_KEYS.warning]: softInfoMessage,
            [STORAGE_KEYS.loadedCount]: estimatedLoadedComments,
            [STORAGE_KEYS.taskId]: taskId,
            [STORAGE_KEYS.analysisAvailability]: analysisAvailability
          },
          { status: "loading", sessionId, taskId }
        );
      }

      if (!stillCurrent("before_dom_grab")) return;

      await safeSetAnalysisStateForSession(
        tabId,
        sessionId,
        {
          [STORAGE_KEYS.status]: "loading",
          [STORAGE_KEYS.error]: "",
          [STORAGE_KEYS.errorCode]: "",
          [STORAGE_KEYS.pageUrl]: url,
          [STORAGE_KEYS.step]: "Reading current page",
          [STORAGE_KEYS.detail]: "Extracting currently loaded comments from the page...",
          [STORAGE_KEYS.progress]: 12,
          [STORAGE_KEYS.count]: 0,
          [STORAGE_KEYS.loadedCount]: estimatedLoadedComments,
          [STORAGE_KEYS.backendCount]: 0,
          [STORAGE_KEYS.taskId]: taskId
        },
        { status: "loading", sessionId, taskId }
      );
      await progressTracker.sync({
        progress: 12,
        step: "Reading current page",
        detail: "Extracting currently loaded comments from the page...",
        pageUrl: url,
        loadedCount: estimatedLoadedComments,
        backendCount: 0,
        warning: preflightWarning || ""
      });

      const domCapture = await grabPageDOM(tabId);
      rawHtml =
        typeof domCapture === "string"
          ? domCapture
          : (domCapture?.html || null);
      rawHtmlCaptureDiagnostics =
        typeof domCapture === "object" && domCapture !== null
          ? (domCapture?.diagnostics || null)
          : null;

      const rawHtmlMarkers = summarizeHtmlMarkers(rawHtml || "");

      console.log("[DEBUG][background_dom_capture]", {
        taskId,
        sessionId,
        url,
        rawHtmlMarkers,
        rawHtmlCaptureDiagnostics
      });

      if (isYouTubePlatform(effectiveDetectedPlatform || preflightDiagnostic?.platform)) {
        const liveEstimated = Number(preflightDiagnostic?.estimatedCount || 0);
        const liveMatchedNodes = Number(preflightDiagnostic?.debug?.totalMatchedNodes || 0);
        const clonedYtNodes =
          Number(rawHtmlMarkers.ytdThreadCount || 0) +
          Number(rawHtmlMarkers.ytdViewModelCount || 0) +
          Number(rawHtmlMarkers.ytdCommentRendererCount || 0);

        if ((liveEstimated > 0 || liveMatchedNodes > 0) && clonedYtNodes === 0) {
          console.warn("[YT DEBUG][background_mismatch_live_vs_clone]", {
            taskId,
            url,
            preflightDiagnostic,
            rawHtmlMarkers,
            rawHtmlCaptureDiagnostics
          });
        }
      }
    }

    // Deep mode also benefits from the frontend's rendered DOM. The basic
    // block above only runs for `mode === "basic"`; for deep we add a thin
    // capture path so the backend gets the same already-hydrated content
    // the user is looking at. On heavy SPAs (JB Hi-Fi etc.) the rendered
    // DOM is the *only* place reviews actually live — without it, deep
    // mode falls back to fetch_html (no JS) + headless Playwright (often
    // can't reproduce the user's session) and grinds for minutes on
    // adaptive probing for nothing. Cheap insurance.
    if (mode !== "basic" && tabId && !rawHtml) {
      if (!stillCurrent("before_deep_dom_grab")) return;

      await safeSetAnalysisStateForSession(
        tabId,
        sessionId,
        {
          [STORAGE_KEYS.status]: "loading",
          [STORAGE_KEYS.pageUrl]: url,
          [STORAGE_KEYS.step]: "Reading current page",
          [STORAGE_KEYS.detail]: "Capturing the currently rendered page contents...",
          [STORAGE_KEYS.progress]: 12,
          [STORAGE_KEYS.taskId]: taskId
        },
        { status: "loading", sessionId, taskId }
      );

      try {
        const domCapture = await grabPageDOM(tabId);
        rawHtml =
          typeof domCapture === "string"
            ? domCapture
            : (domCapture?.html || null);
        rawHtmlCaptureDiagnostics =
          typeof domCapture === "object" && domCapture !== null
            ? (domCapture?.diagnostics || null)
            : null;

        debugLog("deep_raw_html_capture_ok", {
          tabId,
          taskId,
          rawHtmlBytes: rawHtml ? rawHtml.length : 0
        });
      } catch (error) {
        debugLog("deep_raw_html_capture_failed", {
          tabId,
          taskId,
          error: error?.message || String(error)
        });
        // Deep can still proceed without raw_html — backend will fall
        // back to its existing fetch + Playwright path.
      }
    }

    if (!stillCurrent("before_backend_call")) return;

    const outgoingRawHtmlMarkers = summarizeHtmlMarkers(rawHtml || "");
    console.log("[DEBUG][background_before_backend_call]", {
      taskId,
      sessionId,
      url,
      mode,
      fetchComments,
      outgoingRawHtmlMarkers,
      rawHtmlCaptureDiagnostics,
      preflightDiagnostic
    });

    await safeSetAnalysisStateForSession(
      tabId,
      sessionId,
      {
        [STORAGE_KEYS.status]: "loading",
        [STORAGE_KEYS.error]: "",
        [STORAGE_KEYS.errorCode]: "",
        [STORAGE_KEYS.pageUrl]: url,
        [STORAGE_KEYS.step]: "Contacting backend",
        [STORAGE_KEYS.detail]: `${analysisLabel} request is being sent to FastAPI service...`,
        [STORAGE_KEYS.progress]: 20,
        [STORAGE_KEYS.count]: 0,
        [STORAGE_KEYS.loadedCount]: preflightDiagnostic?.estimatedCount || 0,
        [STORAGE_KEYS.backendCount]: 0,
        [STORAGE_KEYS.taskId]: taskId
      },
      { status: "loading", sessionId, taskId }
    );
    await progressTracker.sync({
      progress: 20,
      step: "Contacting backend",
      detail: `${analysisLabel} request is being sent to FastAPI service...`,
      pageUrl: url,
      loadedCount: preflightDiagnostic?.estimatedCount || 0,
      backendCount: 0,
      warning: preflightWarning || ""
    });
    // Wait-stage texts differ per mode: Basic only runs the summary agent
    // (no themes/sentiment/audience profiling), so the previous "combining
    // topic, profile, and sentiment" copy was Deep-mode wording leaking into
    // Basic. Also extend the timeline beyond 14s with periodic "still
    // working" stages so the popup does not freeze at 86% when the backend
    // takes 30-120s on a heavy page (the previous schedule exhausted at 14s
    // and the popup sat motionless until the response arrived).
    const analyzingDetail = isDeepMode
      ? "The language model has received the comments and started analyzing themes, sentiment, and audience signals..."
      : "The language model has received the comments and is reading them to write the overall summary...";
    const synthDetail = isDeepMode
      ? "The model is combining topic, profile, and sentiment findings into a final report..."
      : "The model is shaping the comments into a concise overall summary...";

    backendWaitStages.start([
      {
        delayMs: 1800,
        progress: 28,
        step: "Backend request accepted",
        detail: "FastAPI has received the page data and is preparing the analysis payload...",
        pageUrl: url,
        loadedCount: preflightDiagnostic?.estimatedCount || 0,
        backendCount: 0,
        warning: preflightWarning || ""
      },
      {
        delayMs: 5200,
        progress: 38,
        step: "Preparing model analysis",
        detail: "Comments are being cleaned and packaged for the language model...",
        pageUrl: url,
        loadedCount: preflightDiagnostic?.estimatedCount || 0,
        backendCount: 0,
        warning: preflightWarning || ""
      },
      {
        delayMs: 9000,
        progress: 80,
        step: "Model is analyzing comments",
        detail: analyzingDetail,
        pageUrl: url,
        loadedCount: preflightDiagnostic?.estimatedCount || 0,
        backendCount: 0,
        warning: preflightWarning || ""
      },
      {
        delayMs: 14000,
        progress: 86,
        step: "Synthesizing findings",
        detail: synthDetail,
        pageUrl: url,
        loadedCount: preflightDiagnostic?.estimatedCount || 0,
        backendCount: 0,
        warning: preflightWarning || ""
      },
      {
        delayMs: 25000,
        progress: 88,
        step: "Backend still working",
        detail: "The backend is taking a little longer than usual. Continuing to wait for the response...",
        pageUrl: url,
        loadedCount: preflightDiagnostic?.estimatedCount || 0,
        backendCount: 0,
        warning: preflightWarning || ""
      },
      {
        delayMs: 45000,
        progress: 90,
        step: "Backend still working",
        detail: "The page is heavy or the model is busy. We are still waiting for the analysis to complete...",
        pageUrl: url,
        loadedCount: preflightDiagnostic?.estimatedCount || 0,
        backendCount: 0,
        warning: preflightWarning || ""
      },
      {
        delayMs: 75000,
        progress: 92,
        step: "Backend still working",
        detail: "Still waiting for the backend. You can keep this popup open or click Cancel Analysis to stop.",
        pageUrl: url,
        loadedCount: preflightDiagnostic?.estimatedCount || 0,
        backendCount: 0,
        warning: preflightWarning || ""
      }
    ], {
      // Keep re-writing the 92% "still working" stage every 15s after the
      // initial 75s rampup. Each write bumps storage.analysisUpdatedAt,
      // which (a) counts as SW activity so Chrome doesn't evict us mid-
      // fetch and (b) gives the popup a heartbeat it can use to detect a
      // genuinely-dead SW (no heartbeat in 30s → cache-based recovery).
      repeatLastEveryMs: 15_000
    });

    // (Toolbar badge already set to "in_progress" right after activeRuns
    // was registered, well before the semaphore + preflight gauntlet
    // above. See the call site near `activeRuns.set(tabId, ctx)`.)

    // Page toast for *auto-triggered* runs only. Manual runs fire from a
    // click inside the popup, so the popup is open and already shows a
    // spinner + progress bar + Cancel button — a parallel page toast
    // saying the same thing duplicates the popup's own status and clips
    // visually against it (extension popups dock at top-right). The
    // equivalent in-popup reassurance ("you can close this popup;
    // analysis continues in the background") is rendered inline in
    // LoadingState.vue for that path. Auto-triggered runs, by contrast,
    // start without any user-facing UI: the navigation listener fires
    // performAnalysis directly, the popup is closed, and the user has no
    // signal at all that analysis is underway unless we put one on the
    // page. So gate the toast on `autoTriggered` exclusively.
    if (tabId && autoTriggered) {
      await showPageToast(
        tabId,
        "AI Comment Summarizer started analyzing this page. Click the extension icon (it will show a status badge) to view progress.",
        "info"
      );
    }

    // Concurrency gate: bound how many `/api/analyze` calls run in parallel.
    // If the cap is already saturated, surface a "queued" status so the
    // popup makes it visible that this run is waiting rather than stuck.
    const slotAvailableImmediately =
      analyzeSemaphore.active < analyzeSemaphore.max;
    if (!slotAvailableImmediately) {
      backendWaitStages.stop();
      await safeSetAnalysisStateForSession(
        tabId,
        sessionId,
        {
          [STORAGE_KEYS.status]: "loading",
          [STORAGE_KEYS.pageUrl]: url,
          [STORAGE_KEYS.step]: "Queued",
          [STORAGE_KEYS.detail]: `Up to ${analyzeSemaphore.max} analyses can run at once. Waiting for a slot...`,
          [STORAGE_KEYS.progress]: 22,
          [STORAGE_KEYS.taskId]: taskId
        },
        { status: "loading", sessionId, taskId }
      );
    }

    try {
      await analyzeSemaphore.acquire(controller.signal);
      slotAcquired = true;
    } catch (acquireError) {
      // AbortError here means the run was cancelled while queued; let the
      // outer try/catch produce the standard cancelled response.
      throw acquireError;
    }

    if (!stillCurrent("after_semaphore_acquire")) return;

    if (!slotAvailableImmediately) {
      // Re-prime the wait stages now that we actually own the slot, so the
      // user sees forward progress instead of staying frozen at "Queued".
      backendWaitStages.start([
        {
          delayMs: 200,
          progress: 28,
          step: "Backend request accepted",
          detail: "Slot acquired. Sending the analysis request...",
          pageUrl: url,
          loadedCount: preflightDiagnostic?.estimatedCount || 0,
          backendCount: 0,
          warning: preflightWarning || ""
        }
      ]);
    }

    const response = await fetch(`${BACKEND_BASE_URL}/api/analyze`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        page_url: url,
        mode,
        fetch_comments: fetchComments,
        raw_html: rawHtml,
        task_id: taskId
      }),
      signal: controller.signal
    });

    if (!stillCurrent("after_backend_response")) return;
    backendWaitStages.stop();

    console.log("[DEBUG][background_after_backend_response]", {
      taskId,
      sessionId,
      url,
      status: response.status,
      ok: response.ok
    });

    await safeSetAnalysisStateForSession(
      tabId,
      sessionId,
      {
        [STORAGE_KEYS.status]: "loading",
        [STORAGE_KEYS.pageUrl]: url,
        [STORAGE_KEYS.step]: "Backend response received",
        [STORAGE_KEYS.detail]: "Processing analysis result from FastAPI...",
        [STORAGE_KEYS.progress]: 65,
        [STORAGE_KEYS.taskId]: taskId
      },
      { status: "loading", sessionId, taskId }
    );

    if (!response.ok) {
      let errorDetail = `Server responded with ${response.status}`;

      try {
        const rawText = await response.text();
        try {
          const errorPayload = JSON.parse(rawText);
          errorDetail =
            errorPayload?.detail ||
            errorPayload?.message ||
            rawText ||
            errorDetail;
        } catch {
          errorDetail = rawText || errorDetail;
        }
      } catch {
        // ignore
      }

      console.error("[DEBUG][background_backend_http_error]", {
        taskId,
        sessionId,
        url,
        status: response.status,
        errorDetail,
        preflightDiagnostic,
        rawHtmlCaptureDiagnostics,
        outgoingRawHtmlMarkers
      });

      throw new Error(errorDetail);
    }

    const result = await response.json();

    if (!stillCurrent("after_json_parse")) return;

    console.log("[DEBUG][background_after_json_parse]", {
      taskId,
      sessionId,
      url,
      resultKeys: Object.keys(result || {}),
      backendCommentsCount: Array.isArray(result?.comments) ? result.comments.length : null,
      backendWarning: result?.warning || "",
      fetchDiagnostic: result?.fetch_diagnostic || null
    });

    const raw = result.analysis || result.data || {};
    const comments = result.comments || [];
    const normalizedComments = normalizeComments(comments);

    const perCommentSentiment = Array.isArray(raw.sentiment?.per_comment)
      ? raw.sentiment.per_comment
      : [];
    const sentimentToneByIndex = new Map();
    for (const entry of perCommentSentiment) {
      const idx = Number(entry?.index);
      const tone = String(entry?.tone || "").toLowerCase().trim();
      if (Number.isFinite(idx) && tone) {
        sentimentToneByIndex.set(idx, tone);
      }
    }
    normalizedComments.forEach((c, i) => {
      const tone = sentimentToneByIndex.get(i);
      if (tone) {
        c.sentimentTone = tone;
      }
    });
    console.log("[DEBUG][normalized_comments_likes_check]", {
      taskId,
      sessionId,
      target: normalizedComments
        .filter((c) => String(c?.text || "").includes("我害怕你心碎"))
        .map((c) => ({
          text: String(c.text || "").slice(0, 160),
          author: c.author,
          likes: c.likes,
          timestamp: c.timestamp
        }))
    });
    const behavioralProfile = raw.user_profile?.behavioral_profile || {};
    const audienceProfile = raw.user_profile?.audience_profile || [];
    const contextProfile = raw.context || {};
    const backendWarning = result.warning || "";
    const diagnostic = result.fetch_diagnostic || preflightDiagnostic || null;
    const mergedWarning = backendWarning || preflightWarning || "";
    const preflightLoadedCount = Number(preflightDiagnostic?.estimatedCount || 0);
    const backendLoadedCount = readBackendLoadedCount(
      diagnostic,
      normalizedComments.length
    );

    console.log("[DEBUG][background_effective_counts]", {
      taskId,
      sessionId,
      preflightLoadedCount,
      backendLoadedCount,
      normalizedCount: normalizedComments.length,
      diagnostic
    });

    const finalAnalysisAvailability = buildBackendAnalysisAvailability(backendLoadedCount, {
      deepCountGateBypassed:
        allowsDeepWithoutLoadedCommentGate(diagnostic) ||
        allowsDeepWithoutLoadedCommentGate(backendPlatformProfile)
    });

    await safeSetAnalysisStateForSession(
      tabId,
      sessionId,
      {
        [STORAGE_KEYS.status]: "loading",
        [STORAGE_KEYS.pageUrl]: url,
        [STORAGE_KEYS.step]: "Comments collected",
        [STORAGE_KEYS.detail]: isDeepMode
          ? "Preparing deep analysis results..."
          : "Preparing quick analysis results...",
        [STORAGE_KEYS.progress]: 88,
        [STORAGE_KEYS.count]: normalizedComments.length,
        [STORAGE_KEYS.loadedCount]: backendLoadedCount,
        [STORAGE_KEYS.backendCount]: normalizedComments.length,
        [STORAGE_KEYS.warning]: mergedWarning,
        [STORAGE_KEYS.analysisAvailability]: finalAnalysisAvailability,
        [STORAGE_KEYS.taskId]: taskId
      },
      { status: "loading", sessionId, taskId }
    );
    await progressTracker.sync({
      progress: 88,
      step: "Comments collected",
      detail: isDeepMode
        ? "Preparing deep analysis results..."
        : "Preparing quick analysis results...",
      pageUrl: url,
      loadedCount: backendLoadedCount,
      backendCount: normalizedComments.length,
      warning: mergedWarning
    });
    progressTracker.startRamp({
      from: 88,
      to: 92,
      step: "Synthesizing insights",
      detail: isDeepMode
        ? "Organizing deep insights, profile outputs, and sentiment summaries..."
        : "Organizing summary and ranking the most valuable comments...",
      pageUrl: url,
      loadedCount: backendLoadedCount,
      backendCount: normalizedComments.length,
      warning: mergedWarning,
      intervalMs: 1400,
      increment: 4
    });

    const positiveScore =
      raw.sentiment?.tone_distribution?.positive ??
      raw.sentiment?.positive ??
      0.5;

    const { topComments, avgDensity, avgDecay, weightedSentimentScore } =
      rankAndExtractGoldenComments(normalizedComments, positiveScore, url);
    console.log("[DEBUG][golden_comments_selected]", {
      taskId,
      sessionId,
      topComments: topComments.map((c) => ({
        text: String(c?.text || "").slice(0, 160),
        author: c?.author,
        likes: c?.likes,
        finalScore: c?.finalScore,
        densityWeight: c?.densityWeight,
        decayWeight: c?.decayWeight
      }))
    });

    const radar = buildBehaviorRadarFromLLM(behavioralProfile, contextProfile);

    let dynamicPattern = "Standard Discussion";
    if ((behavioralProfile.discussion_style || "").toLowerCase() === "analytical") {
      dynamicPattern = "Analytical Discussion";
    } else if ((behavioralProfile.discussion_style || "").toLowerCase() === "debative") {
      dynamicPattern = "Debative Discussion";
    } else if ((behavioralProfile.discussion_style || "").toLowerCase() === "advisory") {
      dynamicPattern = "Advisory Discussion";
    } else if (avgDensity > 0.8) {
      dynamicPattern = positiveScore > 0.6 ? "Viral Appreciation" : "Controversial Burst";
    }

    // Plain time-vocabulary labels for the KPI chip. The previous wording
    // ("Mixed Validity" / "Historical Context") used "validity" as a stand-in
    // for "recency", which read as "is this data trustworthy?" rather than
    // "is this discussion recent?". The tooltip in App.vue spells out the
    // freshness meaning so the chip itself can stay short.
    let dynamicValidity = "Recent + older mix";
    const temporalRelevance = (behavioralProfile.temporal_relevance || "").toLowerCase();
    if (temporalRelevance === "highly_current") {
      dynamicValidity = "Recent activity";
    } else if (temporalRelevance === "historical") {
      dynamicValidity = "Older archive";
    } else if (!temporalRelevance && avgDecay > 0.5) {
      dynamicValidity = "Recent activity";
    }

    const finalInsights = buildStorageSafeInsights({
      result,
      raw,
      summary: raw.summary,
      topComments,
      positiveScore,
      weightedSentimentScore,
      dynamicPattern,
      dynamicValidity,
      behavioralProfile,
      audienceProfile,
      contextProfile,
      radar,
      diagnostic,
      mergedWarning,
      sessionId,
      taskId,
      isDeepMode
    });

    await safeSetAnalysisStateForSession(
      tabId,
      sessionId,
      {
        [STORAGE_KEYS.status]: "loading",
        [STORAGE_KEYS.pageUrl]: url,
        [STORAGE_KEYS.step]: "Finalizing report",
        [STORAGE_KEYS.detail]: isDeepMode
          ? "Formatting deep analysis insights..."
          : "Formatting quick analysis insights...",
        [STORAGE_KEYS.progress]: 94,
        [STORAGE_KEYS.count]: normalizedComments.length,
        [STORAGE_KEYS.loadedCount]: backendLoadedCount,
        [STORAGE_KEYS.backendCount]: normalizedComments.length,
        [STORAGE_KEYS.warning]: mergedWarning,
        [STORAGE_KEYS.analysisAvailability]: finalAnalysisAvailability,
        [STORAGE_KEYS.taskId]: taskId
      },
      { status: "loading", sessionId, taskId }
    );
    await progressTracker.sync({
      progress: 96,
      step: "Finalizing report",
      detail: isDeepMode
        ? "Formatting deep analysis insights..."
        : "Formatting quick analysis insights...",
      pageUrl: url,
      loadedCount: backendLoadedCount,
      backendCount: normalizedComments.length,
      warning: mergedWarning
    });

    if (!stillCurrent("before_done_write")) return;

    console.log("[background] writing final result to storage", {
      sessionId,
      taskId,
      resultBytes: estimatePayloadBytes(finalInsights),
      summaryPreview: (finalInsights?.summary || "").slice(0, 80)
    });

    const wroteDone = await safeSetAnalysisStateForSession(
      tabId,
      sessionId,
      {
        [STORAGE_KEYS.status]: "done",
        [STORAGE_KEYS.result]: finalInsights,
        [STORAGE_KEYS.error]: "",
        [STORAGE_KEYS.errorCode]: "",
        [STORAGE_KEYS.pageUrl]: url,
        [STORAGE_KEYS.step]: "Analysis completed",
        [STORAGE_KEYS.detail]: isDeepMode
          ? "Deep comment insights are ready to display."
          : "Quick analysis is ready. Run Deep Analysis for advanced profiling.",
        [STORAGE_KEYS.progress]: 100,
        [STORAGE_KEYS.count]: normalizedComments.length,
        [STORAGE_KEYS.loadedCount]: backendLoadedCount,
        [STORAGE_KEYS.backendCount]: normalizedComments.length,
        [STORAGE_KEYS.warning]: mergedWarning,
        [STORAGE_KEYS.analysisAvailability]: finalAnalysisAvailability,
        [STORAGE_KEYS.taskId]: ""
      },
      { status: "done", sessionId, taskId }
    );
    progressTracker.stop();

    if (wroteDone) {
      console.log("[background] storage write complete: done", { sessionId, taskId });
      notifyUiStateChanged({
        action: "ANALYSIS_COMPLETED",
        status: "done",
        tabId,
        sessionId,
        taskId
      });
    }

    if (tabId) {
      // Toolbar badge first — that's where users glance, even more than at
      // the page toast. Auto-clears after 30s so it doesn't linger
      // indefinitely if the user never opens the popup.
      setStatusBadge(tabId, "complete");
      await showPageToast(
        tabId,
        "Analysis complete. Click the extension to view results.",
        "success"
      );
    }

    return {
      status: "done",
      action: isDeepMode ? "START_DEEP_ANALYSIS" : "START_ANALYSIS",
      sessionId,
      taskId
    };
  } catch (error) {
    backendWaitStages.stop();
    progressTracker.stop();
    if (error.name === "AbortError") {
      console.warn("Analysis request was cancelled.");
      debugLog("performAnalysis:abort", {
        url,
        mode,
        taskId,
        sessionId
      });
      return {
        status: "cancelled",
        action: isDeepMode ? "START_DEEP_ANALYSIS" : "START_ANALYSIS",
        sessionId,
        taskId
      };
    }

    console.error("Background analysis error:", error);
    debugLog("performAnalysis:error", {
      url,
      mode,
      fetchComments,
      taskId,
      sessionId,
      errorName: error?.name || "",
      errorMessage: error?.message || String(error)
    });

    if (!stillCurrent("error_handler")) return;

    // Classify the failure. The popup paints a "tip" instead of a
    // scary "Analysis failed" card for network-level errors (backend
    // unreachable, CORS-blocked, page CSP forbids the request, etc.)
    // because from the user's perspective those failures are
    // indistinguishable from "this page just isn't analyzable" — and
    // the soft tip surface is more honest than the alarming red card.
    //
    // `TypeError: Failed to fetch` is the canonical fingerprint: the
    // browser's fetch() throws TypeError with that exact message whenever
    // the request never made it to a server response. Other names
    // (DOMException for network conditions, etc.) also flow here.
    const errorMessage = error?.message || String(error);
    const errorName = error?.name || "";
    const isNetworkFailure =
      errorName === "TypeError" ||
      /failed to fetch|networkerror|network request failed|load failed/i.test(errorMessage);

    const classifiedCode = isNetworkFailure
      ? ERROR_CODES.NETWORK_ERROR
      : ERROR_CODES.ANALYSIS_FAILED;
    const friendlyMessage = isNetworkFailure
      ? "Couldn't reach the analysis service. Either the backend isn't running, or this page doesn't expose analyzable comments."
      : (errorMessage || "An unexpected error occurred during analysis.");
    const friendlyStep = isNetworkFailure
      ? "This page isn't analyzable right now"
      : "Analysis failed";

    await safeSetAnalysisStateForSession(
      tabId,
      sessionId,
      {
        [STORAGE_KEYS.status]: "error",
        [STORAGE_KEYS.result]: null,
        [STORAGE_KEYS.error]: friendlyMessage,
        [STORAGE_KEYS.errorCode]: classifiedCode,
        [STORAGE_KEYS.pageUrl]: url,
        [STORAGE_KEYS.step]: friendlyStep,
        [STORAGE_KEYS.detail]: friendlyMessage,
        [STORAGE_KEYS.progress]: 100,
        [STORAGE_KEYS.count]: 0,
        [STORAGE_KEYS.loadedCount]: 0,
        [STORAGE_KEYS.backendCount]: 0,
        [STORAGE_KEYS.taskId]: ""
      },
      {
        status: "error",
        sessionId,
        taskId,
        errorCode: classifiedCode
      }
    );

    if (tabId) {
      // Red exclamation-mark badge so the failure is visible on the
      // toolbar icon even if the user is on a different tab when the
      // analysis errors out.
      setStatusBadge(tabId, "error");
      await showPageToast(
        tabId,
        `Analysis failed: ${error.message || "Unknown error"}`,
        "error"
      );
    }

    return {
      status: "error",
      action: isDeepMode ? "START_DEEP_ANALYSIS" : "START_ANALYSIS",
      sessionId,
      taskId,
      message: error.message || "Unknown background error"
    };
  } finally {
    backendWaitStages.stop();
    progressTracker.stop();
    debugLog("performAnalysis:finally", {
      url,
      mode,
      tabId,
      taskId,
      sessionId,
      requestId,
      slotAcquired,
      activeRuns: activeRuns.size,
      semaphoreActive: analyzeSemaphore.active,
      semaphorePending: analyzeSemaphore.pending
    });
    if (tabId) {
      releaseKeepAlivePort(tabId, keepAlivePorts);
    }

    // Release the concurrency slot only if we actually acquired one. If the
    // run was aborted while queued, the queued entry's reject path already
    // handled cleanup and `slotAcquired` is still false.
    if (slotAcquired) {
      analyzeSemaphore.release();
    }

    // Drop the registry entry only if WE still own it. A same-tab takeover
    // (cancelRun followed by a new performAnalysis) would have replaced
    // activeRuns.get(tabId) with the new ctx — clearing unconditionally
    // would wipe THEIR run and break their staleness check.
    if (isCurrentRun(tabId, ctx)) {
      activeRuns.delete(tabId);
    }
  }
}
