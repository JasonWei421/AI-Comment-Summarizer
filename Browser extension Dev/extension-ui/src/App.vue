<script setup>
import { ref, onMounted, onUnmounted, computed, nextTick } from 'vue'
import LoadingState from './components/LoadingState.vue'
import DeepInsightSection from './components/DeepInsightSection.vue'
import GoldenCommentsSection from './components/GoldenCommentsSection.vue'
import SentimentGauge from './components/SentimentGauge.vue'
import NoCommentsState from './components/NoCommentsState.vue'
import ErrorState from './components/ErrorState.vue'
import CancelledState from './components/CancelledState.vue'
import InitialState from './components/InitialState.vue'
import SettingsDrawer from './components/SettingsDrawer.vue'
import {
  STORAGE_KEYS,
  TAB_KEY_PREFIX,
  tabKey,
  allTabKeysFor,
  urlCacheKey
} from '../public/constants/storageKeys.js'
import { MIN_DEEP_COMMENTS } from '../public/constants/analysisConfig.js'
import {
  ADAPTED_PLATFORMS,
  AUTO_START_PLATFORMS_KEY,
  isPlatformAutoStartEnabled
} from '../public/constants/platforms.js'

// ─── Constants ──────────────────────────────────────────────────────────
// Hoisted out of the reactive code so we don't rebuild the same default
// shape on every reset / snapshot apply.

const INITIAL_STEP = "Initializing..."
const INITIAL_DETAIL = "Preparing analysis task..."

// Frozen so accidental mutation throws in dev — the popup treats this as
// an immutable seed and either copies-on-reset or replaces wholesale.
const ANALYSIS_AVAILABILITY_DEFAULT = Object.freeze({
  canAnalyze: true,
  baseEnabled: true,
  deepEnabled: true,
  loadedCount: 0,
  reason: ""
})

const buildDefaultAvailability = () => ({ ...ANALYSIS_AVAILABILITY_DEFAULT })

// `chrome` is undefined in `vite dev` outside the extension host. Every
// access to chrome.* is guarded against this once at the top, then the
// individual call-sites just check the specific sub-API they need.
const hasChromeRuntime = typeof chrome !== "undefined"

const popupDebug = (stage, payload = {}) => {
  console.debug(`[popup][${stage}]`, payload)
}

// ─── Reactive state ─────────────────────────────────────────────────────

const insights = ref(null)
const errorMsg = ref("")
const errorCode = ref("")
const currentPageUrl = ref("")
const expandedComments = ref({})
const overflowingComments = ref({})
const warningMsg = ref("")
const currentSessionId = ref("")
const currentTaskId = ref("")
const analysisStatus = ref("idle")
const analysisAvailability = ref(buildDefaultAvailability())

// Derived from `analysisStatus`. Previously a separate ref kept manually
// in sync with the status across ~6 mutation sites — every place that
// flipped status had to remember to flip isLoading too. As a computed
// they can never drift.
const isLoading = computed(
  () => analysisStatus.value === "loading" || analysisStatus.value === "cancelling"
)
const isCancelling = computed(() => analysisStatus.value === "cancelling")
const hasInsights = computed(() => !!insights.value)

// The id of the tab the popup is currently showing. We treat this as the
// single source of truth for "whose state am I rendering?" — every storage
// read and onChanged filter routes through it. Refreshed on mount and on
// every chrome.tabs.onActivated event so switching tabs re-renders the
// popup with that tab's snapshot.
const currentTabId = ref(null)
// Tracks whether the most recent state load came from the URL-keyed TTL
// cache rather than a live tab snapshot, so the UI can surface a
// "Cached result" hint when appropriate.
const isShowingCachedResult = ref(false)

// ─── Auto-start preferences ─────────────────────────────────────────────
// Two related settings, both stored in chrome.storage.sync:
//   - genericAutoStart: opt-in flag for the catch-all detector (default off
//     because generic selectors trigger on too many marginal pages).
//   - platformAutoStart: per-adapted-platform map. Default = every platform
//     enabled (opt-out). See public/constants/platforms.js for the rationale.

const genericAutoStart = ref(false)

const buildDefaultPlatformPrefs = () => {
  const next = {}
  for (const platform of ADAPTED_PLATFORMS) next[platform.key] = true
  return next
}

const platformAutoStart = ref(buildDefaultPlatformPrefs())

// Settings drawer visibility. The drawer hosts the auto-start
// preferences (and any future settings); when closed the popup shows
// the regular analyze/result flow. Idle footer surfaces the current
// auto-start enable count as a clickable link to open the drawer so
// the feature stays discoverable without crowding the main surface.
const settingsOpen = ref(false)
const openSettings = () => { settingsOpen.value = true }
const closeSettings = () => { settingsOpen.value = false }

const setSyncStorage = (payload) => new Promise((resolve) => {
  // Single guarded helper. Returns immediately when we're outside the
  // extension host (vite dev) so toggle handlers don't blow up.
  if (!hasChromeRuntime || !chrome.storage?.sync) {
    resolve()
    return
  }
  chrome.storage.sync.set(payload, () => {
    void chrome.runtime?.lastError
    resolve()
  })
})

const loadAutoStartPrefs = async () => {
  if (!hasChromeRuntime || !chrome.storage?.sync) return
  try {
    const data = await new Promise((resolve) => {
      chrome.storage.sync.get(
        { autoStartOnGeneric: false, [AUTO_START_PLATFORMS_KEY]: {} },
        resolve
      )
    })
    genericAutoStart.value = !!data?.autoStartOnGeneric
    const prefs = data?.[AUTO_START_PLATFORMS_KEY] || {}
    const next = {}
    for (const platform of ADAPTED_PLATFORMS) {
      next[platform.key] = isPlatformAutoStartEnabled(prefs, platform.key)
    }
    platformAutoStart.value = next
  } catch (error) {
    popupDebug("loadAutoStartPrefs:error", {
      message: error?.message || String(error)
    })
  }
}

const toggleGenericAutoStart = async () => {
  const next = !genericAutoStart.value
  genericAutoStart.value = next
  await setSyncStorage({ autoStartOnGeneric: next })
}

// Both single-platform and master toggles write the entire prefs object
// from the in-memory state. The previous code did a read-modify-write
// against sync to "preserve siblings", but the in-memory state IS the
// source of truth for those siblings — re-reading just adds a roundtrip.
const persistPlatformPrefs = async (nextMap) => {
  await setSyncStorage({ [AUTO_START_PLATFORMS_KEY]: { ...nextMap } })
}

const togglePlatformAutoStart = async (platformKey) => {
  if (!platformKey) return
  const next = !platformAutoStart.value[platformKey]
  const nextMap = { ...platformAutoStart.value, [platformKey]: next }
  platformAutoStart.value = nextMap
  await persistPlatformPrefs(nextMap)
}

const enabledAdaptedPlatformCount = computed(() =>
  ADAPTED_PLATFORMS.reduce(
    (count, p) => count + (platformAutoStart.value[p.key] ? 1 : 0),
    0
  )
)

// Master switch is "on" iff every adapted platform is enabled. Mixed
// state reads as "off" so a click sets all ON.
const allPlatformsOn = computed(
  () => enabledAdaptedPlatformCount.value === ADAPTED_PLATFORMS.length
)
const platformsMasterIsMixed = computed(() => {
  const n = enabledAdaptedPlatformCount.value
  return n > 0 && n < ADAPTED_PLATFORMS.length
})

const togglePlatformsMaster = async (event) => {
  // Click handler lives on the <label>; @click.stop on the template would
  // also cover this, but doing it here makes the JS-only contract explicit
  // for any future programmatic invocation.
  event?.stopPropagation?.()
  const next = !allPlatformsOn.value
  const nextMap = {}
  for (const platform of ADAPTED_PLATFORMS) nextMap[platform.key] = next
  platformAutoStart.value = nextMap
  await persistPlatformPrefs(nextMap)
}

// "X of Y on" indicator for the outer panel header. Includes the generic
// toggle as one of the slots so the chip reflects every switch the user
// can flip inside the panel.
const totalAutoStartToggleCount = ADAPTED_PLATFORMS.length + 1
const enabledAutoStartToggleCount = computed(
  () => enabledAdaptedPlatformCount.value + (genericAutoStart.value ? 1 : 0)
)

const currentStep = ref(INITIAL_STEP)
const currentDetail = ref(INITIAL_DETAIL)
const progressPercent = ref(0)
const loadedCommentCount = ref(0)
const backendCommentCount = ref(0)

const isDeepResult = computed(() => {
  const mode = insights.value?.analysisMode
  return mode === "deep" || mode === "deep_comments"
})

const analyzedCommentCount = computed(() => {
  const fromBackend = Number(backendCommentCount.value || 0)
  if (fromBackend > 0) return fromBackend
  const fromAvailability = Number(analysisAvailability.value?.loadedCount || 0)
  return fromAvailability > 0 ? fromAvailability : 0
})

// Vendor-reported review breakdown (currently only set by the backend's
// Bazaarvoice adapter). Shape: { total, with_text, ratings_only, vendor }.
// Derived from `insights` rather than stored separately so it auto-clears
// whenever the rest of the result is reset.
//
// We require BOTH that coverage exists AND that `total > with_text` —
// otherwise the tooltip would just say "18 with text · 0 rating-only" for
// products that don't have any rating-only reviews, which is more clutter
// than insight. The tooltip earns its place when there's a gap to explain.
const coverageBreakdown = computed(() => {
  const cov = insights.value?.coverage
  if (!cov || typeof cov !== "object") return null
  const total = Number(cov.total || 0)
  const withText = Number(cov.with_text || 0)
  const ratingsOnly = Number(cov.ratings_only || 0)
  if (total <= 0 || total <= withText) return null
  return { total, withText, ratingsOnly }
})

// Tooltip for the temporal-relevance KPI chip. The chip's own label is
// short ("Recent activity" / "Older archive" / "Recent + older mix") and
// the tooltip explains what each state implies for the analysis. Falls
// back to a generic line if a future backend value lands here that we
// haven't mapped — better than parroting the chip text.
const validityTooltip = computed(() => {
  const value = insights.value?.sentiment?.validity || ""
  switch (value) {
    case "Recent activity":
      return "Most comments are recent — this analysis reflects how people feel about the page right now."
    case "Older archive":
      return "Most comments are older — useful as historical context, but may not reflect today's reception."
    case "Recent + older mix":
      return "Comments span recent and older posts — read the analysis as an overall view rather than a snapshot of today."
    default:
      return value ? `Discussion freshness: ${value}` : ""
  }
})

const showNoCommentsState = computed(() => {
  const msg = errorMsg.value || ""

  return (
    errorCode.value === "NO_COMMENTS" ||
    msg.includes("No comments were detected") ||
    msg.includes("no comments are currently loaded") ||
    msg.includes("load some comments before analyzing") ||
    // page_analyzability.py composite gate rejections — three reasons
    // all surface as soft tips. The substrings below mirror the user-
    // facing messages in utils/page_analyzability.py so any reason
    // ("blocked_host" / "code_fragments" / "document_text") routes
    // through the same friendly NoCommentsState card.
    msg.includes("does not appear to have user comments") ||
    msg.includes("document or code editor") ||
    msg.includes("doesn't look like user comments") ||
    msg.includes("looks like source code") ||
    // Cloud Apify router signalled it hit its downstream cap before
    // the platform actor (today only Reddit) returned data. Surface as a
    // soft tip with retry guidance rather than a red error card —
    // retrying on a smaller thread is a legitimate user action. Match
    // on stable substrings that don't include the specific second count
    // so we don't have to chase the frontend when the cap is tuned.
    msg.includes("Reddit comment scraping exceeded") ||
    msg.includes("very large or Reddit is rate-limiting")
  )
})

const showGenericErrorState = computed(() => {
  return !!errorMsg.value && !showNoCommentsState.value
})

const showCancelledState = computed(() => analysisStatus.value === "cancelled" && !hasInsights.value)
const deepAnalysisBlockReason = computed(() => {
  const loadedCount = Number(analysisAvailability.value?.loadedCount || 0)
  const reason = String(analysisAvailability.value?.reason || "").trim()

  if (loadedCount > 0 && loadedCount <= MIN_DEEP_COMMENTS) {
    return reason || `Deep Analysis requires more than ${MIN_DEEP_COMMENTS} backend-verified comments.`
  }

  if (analysisAvailability.value?.deepEnabled === false) {
    return reason || `Deep Analysis requires more than ${MIN_DEEP_COMMENTS} backend-verified comments.`
  }

  return ""
})

const loadingMessages = [
  "Fetching current webpage info...",
  "Scraping comment data...",
  "Cleaning data and removing noise...",
  "Summary Agent is extracting key points...",
  "Profile Agent is analyzing audience...",
  "Sentiment Agent is evaluating sentiment...",
  "Deep analysis in progress, compiling report..."
]

const LOADING_FALLBACK_MSG = loadingMessages[0]

// Table replaces an 11-step if/else cascade. Each entry: list of substring
// matchers (lowercased), then the user-facing message. First entry whose
// matchers are all satisfied wins. Stored as a module-level array so it's
// allocated once, not on every tick of the loading animation interval.
const LOADING_DERIVE_RULES = Object.freeze([
  ["Checking currently loaded comments...", ["inspect"]],
  ["Checking currently loaded comments...", ["checking whether enough comments"]],
  ["Reading comment content from the current page...", ["reading current page"]],
  ["Reading comment content from the current page...", ["extracting currently loaded comments"]],
  ["Sending analysis request to backend...", ["contacting backend"]],
  ["Sending analysis request to backend...", ["request is being sent"]],
  ["Backend accepted the request and is preparing comment data...", ["backend request accepted"]],
  ["Preparing comments for the language model...", ["preparing model analysis"]],
  ["The language model is analyzing themes, sentiment, and audience signals...", ["model is analyzing comments"]],
  ["Combining model findings into a coherent report...", ["synthesizing findings"]],
  ["Receiving analysis result from backend...", ["backend response received"]],
  ["Structuring comments for analysis...", ["comments collected"]],
  ["Formatting insights for display...", ["finalizing report"]],
  ["Formatting insights for display...", ["formatting"]],
  ["Analysis completed.", ["analysis completed"]]
])

const currentLoadingMsg = ref(LOADING_FALLBACK_MSG)
let loadingInterval = null

const deriveLoadingMessage = (step = "", detail = "", status = "") => {
  if (status === "cancelling") return "Cancelling analysis..."
  const raw = `${step || ""} ${detail || ""}`.toLowerCase()
  for (const [message, matchers] of LOADING_DERIVE_RULES) {
    if (matchers.every((m) => raw.includes(m))) return message
  }
  return detail || step || LOADING_FALLBACK_MSG
}

const syncLoadingMessage = () => {
  currentLoadingMsg.value = deriveLoadingMessage(
    currentStep.value,
    currentDetail.value,
    analysisStatus.value
  )
}

const startLoadingAnimation = () => {
  if (loadingInterval) return
  let step = 0
  syncLoadingMessage()
  loadingInterval = setInterval(() => {
    step++
    const synced = deriveLoadingMessage(
      currentStep.value,
      currentDetail.value,
      analysisStatus.value
    )
    if (synced && synced !== LOADING_FALLBACK_MSG) {
      currentLoadingMsg.value = synced
      return
    }
    currentLoadingMsg.value = loadingMessages[Math.min(step, loadingMessages.length - 1)]
  }, 2500)
}

const stopLoadingAnimation = () => {
  if (loadingInterval) {
    clearInterval(loadingInterval)
    loadingInterval = null
  }
}
// `startStoragePolling` removed: chrome.storage.onChanged is the proper
// signal for storage updates and `handleStorageChange` is wired in
// onMounted, so the 1.5s polling interval was strictly redundant.

const checkCommentOverflow = async () => {
  await nextTick()

  const elements = document.querySelectorAll('.comment-text')
  const nextOverflowState = {}

  elements.forEach((el, index) => {
    const isExpanded = !!expandedComments.value[index]

    if (isExpanded) {
      nextOverflowState[index] = true
      return
    }

    nextOverflowState[index] = el.scrollHeight > el.clientHeight + 1
  })

  overflowingComments.value = nextOverflowState
}

const toggleComment = async (index) => {
  expandedComments.value[index] = !expandedComments.value[index]
  await checkCommentOverflow()
}

// Reset the comment-expansion bookkeeping. Every status transition wipes
// these — they belong to the previous run's results, not the new one.
// Also resets the Summary clamp state for the same reason: the previous
// summary's expand-state shouldn't leak into the next run's display.
const resetCommentDisclosure = () => {
  expandedComments.value = {}
  overflowingComments.value = {}
}

const applyAnalysisState = async (
  status,
  result,
  error,
  nextErrorCode = "",
  sessionId = "",
  taskId = ""
) => {
  popupDebug("applyAnalysisState", {
    status,
    sessionId,
    taskId,
    hasResult: !!result,
    error: error || "",
    errorCode: nextErrorCode || ""
  })

  analysisStatus.value = status || "idle"

  if (status === "loading" || status === "cancelling") {
    if (sessionId && sessionId !== currentSessionId.value) {
      insights.value = null
      resetCommentDisclosure()
      currentSessionId.value = sessionId
      currentTaskId.value = taskId || ""
    }
    errorMsg.value = ""
    errorCode.value = ""
    syncLoadingMessage()
    startLoadingAnimation()
    return
  }

  // Every terminal status stops the loading animation and clears the
  // comment-disclosure state. The branches below differ only in how they
  // populate insights / errorMsg.
  stopLoadingAnimation()
  resetCommentDisclosure()

  if (status === "cancelled") {
    errorMsg.value = ""
    errorCode.value = ""
    insights.value = result || insights.value || null
    warningMsg.value = result?.warning || warningMsg.value || ""
    currentStep.value = "Analysis cancelled"
    currentDetail.value = "The previous analysis was cancelled."
    currentSessionId.value = sessionId || currentSessionId.value
    currentTaskId.value = taskId || currentTaskId.value
    await checkCommentOverflow()
    return
  }

  if (status === "done") {
    errorMsg.value = ""
    errorCode.value = ""
    insights.value = result
    warningMsg.value = result?.warning || warningMsg.value || ""
    currentSessionId.value = sessionId || currentSessionId.value
    currentTaskId.value = taskId || currentTaskId.value
    await checkCommentOverflow()
    return
  }

  if (status === "error") {
    insights.value = null
    errorMsg.value = error || "Unknown error occurred."
    errorCode.value = nextErrorCode || ""
    warningMsg.value = ""
    currentSessionId.value = sessionId || currentSessionId.value
    currentTaskId.value = taskId || currentTaskId.value
    return
  }

  if (status === "idle") {
    insights.value = null
    errorMsg.value = ""
    errorCode.value = ""
    warningMsg.value = ""
    currentPageUrl.value = ""
    currentSessionId.value = ""
    currentTaskId.value = ""
  }
}

const getActiveTabUrl = async () => {
  const tabs = await chrome.tabs.query({ active: true, currentWindow: true })
  const currentUrl = tabs[0]?.url || ""

  if (!currentUrl) {
    throw new Error("Unable to determine the current tab URL.")
  }

  return currentUrl
}

const sendRuntimeMessage = (payload) => new Promise((resolve, reject) => {
  popupDebug("sendRuntimeMessage", payload)
  chrome.runtime.sendMessage(payload, (response) => {
    const runtimeError = chrome.runtime?.lastError

    if (runtimeError) {
      reject(new Error(runtimeError.message || "Failed to reach the background service worker."))
      return
    }

    if (response?.status === "error") {
      reject(new Error(response.message || "Background request failed."))
      return
    }

    resolve(response || {})
  })
})

// Shared idle-defaults writer. Both `resetAnalysisState` (user-initiated
// clear, fires a CLEAR_ANALYSIS message) and `renderIdleState` (passive
// re-render when no snapshot exists for the active tab) reset the same
// set of refs to the same values; the write-list lives here.
const applyIdleDefaults = ({ clearPageUrl = false } = {}) => {
  stopLoadingAnimation()
  insights.value = null
  errorMsg.value = ""
  errorCode.value = ""
  warningMsg.value = ""
  resetCommentDisclosure()
  currentStep.value = INITIAL_STEP
  currentDetail.value = INITIAL_DETAIL
  currentLoadingMsg.value = LOADING_FALLBACK_MSG
  progressPercent.value = 0
  loadedCommentCount.value = 0
  backendCommentCount.value = 0
  currentSessionId.value = ""
  currentTaskId.value = ""
  analysisStatus.value = "idle"
  isShowingCachedResult.value = false
  analysisAvailability.value = buildDefaultAvailability()
  if (clearPageUrl) currentPageUrl.value = ""
}

const resetAnalysisState = async () => {
  // Capture the tab & URL the user is clearing *before* we wipe the local
  // refs. background.js needs both to wipe the correct namespaced storage:
  //   - tab:<id>:*  (so storage.onChanged doesn't immediately restore the
  //     just-cleared result from the per-tab snapshot)
  //   - urlCache:<url>  (so re-opening the same URL within TTL doesn't
  //     restore the cleared analysis from the URL cache)
  const clearedTabId = currentTabId.value
  const clearedPageUrl = currentPageUrl.value

  applyIdleDefaults({ clearPageUrl: true })

  if (hasChromeRuntime && chrome.runtime?.sendMessage) {
    try {
      await sendRuntimeMessage({
        action: "CLEAR_ANALYSIS",
        tabId: clearedTabId,
        url: clearedPageUrl
      })
    } catch (error) {
      console.warn("Failed to clear background analysis state:", error)
    }
  }
}

// Read the snapshot for a specific tab (tab:<id>:* namespace). Returns null
// when the tab has no recorded state — the caller can then fall back to URL
// cache or treat the page as idle.
const readTabSnapshotFromStorage = async (tabId) => {
  if (!tabId) return null
  const keys = allTabKeysFor(tabId)
  const data = await chrome.storage.local.get(keys)
  let anyPresent = false
  const snapshot = {}
  for (const field of Object.values(STORAGE_KEYS)) {
    const value = data[tabKey(tabId, field)]
    if (value !== undefined) anyPresent = true
    snapshot[field] = value
  }
  return anyPresent ? snapshot : null
}

// Read the URL-keyed TTL cache that background.js writes when a tab closes
// or navigates. Used so re-opening the same URL within the TTL skips the
// LLM round-trip.
const readUrlCacheFromStorage = async (url) => {
  if (!url) return null
  const key = urlCacheKey(url)
  const data = await chrome.storage.local.get([key])
  const entry = data[key]
  if (!entry || typeof entry !== "object") return null
  if (!entry.expiresAt || entry.expiresAt < Date.now()) return null
  return entry
}

// Apply a state snapshot (in the same shape as the flat STORAGE_KEYS map)
// to the popup's reactive refs. Shared by both tab snapshot reads and URL
// cache reads.
const applySnapshot = async (snapshot, { fromCache = false } = {}) => {
  if (!snapshot) return false

  const status = snapshot[STORAGE_KEYS.status]
  const result = snapshot[STORAGE_KEYS.result]
  const error = snapshot[STORAGE_KEYS.error]
  const nextErrorCode = snapshot[STORAGE_KEYS.errorCode] || ""
  const sessionId = snapshot[STORAGE_KEYS.sessionId] || ""
  const taskId = snapshot[STORAGE_KEYS.taskId] || ""

  popupDebug("applySnapshot", {
    fromCache,
    status,
    sessionId,
    taskId,
    hasResult: !!result,
    error: error || "",
    errorCode: nextErrorCode
  })

  // Defensive: a "loading" snapshot without sessionId is malformed (the
  // session id is stamped at the same moment as status by claimSessionOwnership),
  // so don't try to render it. Tab snapshots are written together so this is
  // unlikely, but the guard is cheap.
  if ((status === "loading" || status === "cancelling") && !sessionId) {
    return false
  }

  await applyAnalysisState(status, result, error, nextErrorCode, sessionId, taskId)

  currentPageUrl.value = snapshot[STORAGE_KEYS.pageUrl] || ""
  currentStep.value = snapshot[STORAGE_KEYS.step] || "Initializing..."
  currentDetail.value = snapshot[STORAGE_KEYS.detail] || "Preparing analysis task..."
  progressPercent.value = snapshot[STORAGE_KEYS.progress] || 0
  loadedCommentCount.value = snapshot[STORAGE_KEYS.loadedCount] || 0
  backendCommentCount.value = snapshot[STORAGE_KEYS.backendCount] || 0
  warningMsg.value = snapshot[STORAGE_KEYS.warning] || result?.warning || ""
  analysisAvailability.value =
    snapshot[STORAGE_KEYS.analysisAvailability] || buildDefaultAvailability()
  currentLoadingMsg.value = deriveLoadingMessage(
    currentStep.value,
    currentDetail.value,
    status || analysisStatus.value
  )
  isShowingCachedResult.value = fromCache
  return true
}

// Reset the popup to the default idle state without firing a CLEAR_ANALYSIS
// message (used when switching to a tab that has no snapshot and no cached
// result — the previous tab's state should not bleed through).
const renderIdleState = () => {
  popupDebug("renderIdleState")
  applyIdleDefaults()
}

// Threshold for treating a "loading" snapshot as stuck. The SW writes a
// heartbeat every 15s during long deep-mode fetches (see
// createTimedStageRunner repeatLastEveryMs in background.js), so any gap
// >> 15s is a strong signal that the SW got MV3-evicted mid-fetch and the
// backend's cached result is sitting unread. 45s is conservative — covers
// a missed heartbeat without false-firing on healthy runs.
const STUCK_LOADING_THRESHOLD_MS = 45_000

// Tracks recovery attempts for the current popup session so we never auto-
// retry more than once per stuck snapshot. Resets when the popup closes.
const _recoveryAttempts = new Set()

const _maybeRecoverFromStuckLoading = async (snapshot) => {
  if (!snapshot) return false
  if (snapshot[STORAGE_KEYS.status] !== "loading") return false

  const updatedAt = Number(snapshot[STORAGE_KEYS.updatedAt] || 0)
  if (!updatedAt) return false
  const elapsed = Date.now() - updatedAt
  if (elapsed < STUCK_LOADING_THRESHOLD_MS) return false

  const sessionId = snapshot[STORAGE_KEYS.sessionId] || ""
  if (!sessionId) return false
  if (_recoveryAttempts.has(sessionId)) {
    popupDebug("recover:alreadyAttempted", { sessionId, elapsedMs: elapsed })
    return false
  }
  _recoveryAttempts.add(sessionId)

  const mode = snapshot[STORAGE_KEYS.mode] || ""
  popupDebug("recover:stuckLoadingDetected", {
    sessionId,
    mode,
    elapsedMs: elapsed,
    thresholdMs: STUCK_LOADING_THRESHOLD_MS
  })

  // Re-issue the original analysis. The backend caches successful runs by
  // (url, mode, raw_html_signature), so when the original SW silently
  // completed before being evicted, this call hits the cache and returns
  // the result in ~100ms. When the original run never completed, we just
  // start a fresh run — no worse than the user clicking the button again.
  try {
    if (mode === "deep_comments") {
      await handleDeepAnalyze()
    } else {
      await handleAnalyze()
    }
    return true
  } catch (error) {
    popupDebug("recover:reissueFailed", {
      sessionId,
      mode,
      message: error?.message || String(error)
    })
    return false
  }
}

const loadSavedAnalysisState = async () => {
  if (typeof chrome === "undefined" || !chrome.storage?.local) return

  // Resolve which tab we should render. If currentTabId hasn't been set yet
  // (very first call before onMounted finishes), fall back to a query.
  let tabId = currentTabId.value
  let activeTabUrl = ""
  if (!tabId) {
    try {
      const tabs = await chrome.tabs.query({ active: true, currentWindow: true })
      tabId = tabs[0]?.id ?? null
      activeTabUrl = tabs[0]?.url || ""
      currentTabId.value = tabId
    } catch (error) {
      popupDebug("loadSavedAnalysisState:tabQueryFailed", {
        message: error?.message || String(error)
      })
    }
  } else {
    // Cheap way to fetch the URL of the tab we already know.
    try {
      const tab = await chrome.tabs.get(tabId)
      activeTabUrl = tab?.url || ""
    } catch {
      activeTabUrl = ""
    }
  }

  // Step 1: live tab snapshot — background writes every analysis state
  // mutation under `tab:<tabId>:*` for the tab the run belongs to.
  const snapshot = await readTabSnapshotFromStorage(tabId)
  if (snapshot) {
    await applySnapshot(snapshot, { fromCache: false })
    // Detect MV3-evicted SW: snapshot says loading but storage hasn't
    // been touched in 45s+ (heartbeat would normally bump it every 15s).
    // Trigger silent recovery — backend cache returns the actual result.
    await _maybeRecoverFromStuckLoading(snapshot)
    return
  }

  // Step 2: URL-keyed TTL cache — populated when a tab is closed / navigates
  // away with a usable result. Restoring it lets the user re-open the same
  // page (within URL_CACHE_TTL_MS) without re-running the LLM.
  const cached = await readUrlCacheFromStorage(activeTabUrl)
  if (cached?.snapshot) {
    await applySnapshot(cached.snapshot, { fromCache: true })
    return
  }

  // Step 3: nothing to render for this tab — clear any leftover refs.
  renderIdleState()
}

// chrome.storage.onChanged for the "sync" area: pick up auto-start
// preference flips made in another popup window (rare, but the side
// panel + popup combo can briefly run side by side). Cheap to wire up
// and prevents the toggle states from going stale.
const handleSyncStorageChange = (changes, areaName) => {
  if (areaName !== "sync") return
  if (!changes) return
  if ("autoStartOnGeneric" in changes) {
    genericAutoStart.value = !!changes.autoStartOnGeneric.newValue
  }
  if (AUTO_START_PLATFORMS_KEY in changes) {
    const prefs = changes[AUTO_START_PLATFORMS_KEY].newValue || {}
    const next = {}
    for (const platform of ADAPTED_PLATFORMS) {
      next[platform.key] = isPlatformAutoStartEnabled(prefs, platform.key)
    }
    platformAutoStart.value = next
  }
}

const handleStorageChange = (changes, areaName) => {
  if (areaName === "sync") {
    handleSyncStorageChange(changes, areaName)
    return
  }
  if (areaName !== "local") return

  const tabId = currentTabId.value
  if (!tabId) return
  const tabPrefix = `${TAB_KEY_PREFIX}${tabId}:`

  // Only re-render when something for THIS tab changed. Background no
  // longer writes flat keys — every state mutation is namespaced under
  // `tab:<tabId>:*` — so we can scope strictly by prefix.
  let relevant = false
  for (const key in changes) {
    if (key.startsWith(tabPrefix)) {
      relevant = true
      break
    }
  }
  if (!relevant) return

  loadSavedAnalysisState()
}

const handleTabActivated = async ({ tabId }) => {
  popupDebug("handleTabActivated", { tabId })
  if (!tabId) return
  currentTabId.value = tabId
  await loadSavedAnalysisState()
}

const handleRuntimeMessage = (message) => {
  if (!message) return
  popupDebug("handleRuntimeMessage", message)

  if (
    message.action === "ANALYSIS_STATE_UPDATED" ||
    message.action === "ANALYSIS_COMPLETED"
  ) {
    loadSavedAnalysisState()
  }
}

// Common pre-send setup for both basic and deep analysis kicks. Sets the
// optimistic "loading" state, syncs the loading-screen message, and starts
// the rotating-text animation. Returns nothing — callers send the runtime
// message themselves so they can bail out on error before mutating state.
const beginAnalysisRun = (step, detail) => {
  errorMsg.value = ""
  errorCode.value = ""
  warningMsg.value = ""
  insights.value = null
  resetCommentDisclosure()
  analysisStatus.value = "loading"
  currentStep.value = step
  currentDetail.value = detail
  progressPercent.value = 1
  syncLoadingMessage()
  startLoadingAnimation()
}

const handleAnalysisRunFailure = (logStage, error, fallbackMsg) => {
  popupDebug(logStage, { message: error?.message || String(error) })
  stopLoadingAnimation()
  analysisStatus.value = "idle"
  errorMsg.value = error?.message || fallbackMsg
  errorCode.value = ""
}

const handleAnalyze = async () => {
  if (!hasChromeRuntime || !chrome.runtime?.sendMessage) {
    console.error("Chrome API is unavailable.")
    return
  }

  try {
    const currentUrl = await getActiveTabUrl()
    popupDebug("handleAnalyze:start", { currentUrl })
    currentPageUrl.value = currentUrl

    beginAnalysisRun("Preparing request", "Sending request to background...")

    await sendRuntimeMessage({
      action: "START_ANALYSIS",
      url: currentUrl,
      mode: "basic",
      // Without this, background.js falls back to chrome.tabs.query — which
      // returns whichever tab happens to be active at message-arrival time
      // and may differ from the tab the popup is actually attached to (the
      // user could have switched tabs between the click and the message).
      tabId: currentTabId.value
    })
  } catch (error) {
    handleAnalysisRunFailure(
      "handleAnalyze:error",
      error,
      "Failed before sending analysis request."
    )
  }
}

const handleCancelAnalysis = async () => {
  if (!hasChromeRuntime || !chrome.runtime?.sendMessage) {
    errorMsg.value = "Chrome API is unavailable."
    errorCode.value = ""
    return
  }

  currentStep.value = "Cancelling analysis"
  currentDetail.value = "Stopping the current analysis task..."
  progressPercent.value = 0
  analysisStatus.value = "cancelling"
  syncLoadingMessage()

  try {
    popupDebug("handleCancelAnalysis:start", {
      currentPageUrl: currentPageUrl.value,
      currentTaskId: currentTaskId.value,
      currentSessionId: currentSessionId.value,
      currentTabId: currentTabId.value
    })
    await sendRuntimeMessage({
      action: "CANCEL_ANALYSIS",
      url: currentPageUrl.value,
      taskId: currentTaskId.value,
      sessionId: currentSessionId.value,
      // Without this, background.js can't reliably attribute the cancel to
      // the right tab snapshot when a concurrent new analysis has overwritten
      // the global active-tab pointer. Sending tabId guarantees the cancelled
      // state lands on the popup's currently-displayed tab.
      tabId: currentTabId.value
    })
  } catch (error) {
    handleAnalysisRunFailure(
      "handleCancelAnalysis:error",
      error,
      "Failed to cancel analysis."
    )
  }
}

const handleDeepAnalyze = async () => {
  if (!hasChromeRuntime || !chrome.runtime?.sendMessage) {
    console.error("Chrome API is unavailable.")
    return
  }

  if (deepAnalysisBlockReason.value) {
    popupDebug("handleDeepAnalyze:blocked", {
      loadedCount: analysisAvailability.value?.loadedCount || 0,
      reason: deepAnalysisBlockReason.value
    })
    errorMsg.value = deepAnalysisBlockReason.value
    errorCode.value = ""
    warningMsg.value = ""
    return
  }

  try {
    const targetUrl = currentPageUrl.value || await getActiveTabUrl()
    popupDebug("handleDeepAnalyze:start", { targetUrl })
    currentPageUrl.value = targetUrl

    beginAnalysisRun(
      "Deep comment analysis",
      "Sending deep-analysis request to background..."
    )

    await sendRuntimeMessage({
      action: "START_DEEP_ANALYSIS",
      url: targetUrl,
      mode: "deep_comments",
      fetchComments: true,
      tabId: currentTabId.value
    })
  } catch (error) {
    handleAnalysisRunFailure(
      "handleDeepAnalyze:error",
      error,
      "Failed to start deep analysis."
    )
  }
}

onMounted(async () => {
  // Resolve the active tab BEFORE the first state load so the snapshot read
  // is correctly scoped. loadSavedAnalysisState falls back to a query if
  // currentTabId is null, so this is just a fast-path optimisation.
  if (hasChromeRuntime && chrome.tabs?.query) {
    try {
      const tabs = await chrome.tabs.query({ active: true, currentWindow: true })
      currentTabId.value = tabs[0]?.id ?? null
    } catch (error) {
      popupDebug("onMounted:tabQueryFailed", {
        message: error?.message || String(error)
      })
    }
  }

  await loadSavedAnalysisState()
  await loadAutoStartPrefs()

  if (!hasChromeRuntime) return

  // Tell background to clear any "complete" / "error" toolbar badge for
  // this tab — we've now opened the popup, so the user has acknowledged
  // whatever the badge was advertising. Background ignores the message
  // when an analysis is still in flight (it leaves the "…" badge alone
  // because that's the user's only at-a-glance progress signal).
  if (chrome.runtime?.sendMessage) {
    try {
      chrome.runtime.sendMessage(
        { action: "POPUP_OPENED", tabId: currentTabId.value },
        () => { void chrome.runtime.lastError }
      )
    } catch {
      // Service worker might be inactive; that's fine — the auto-clear
      // timer in background.js handles cleanup eventually.
    }
  }

  // Single onChanged listener routes both "local" and "sync" updates
  // (handleStorageChange forks internally) so we register only once.
  chrome.storage?.onChanged?.addListener(handleStorageChange)
  chrome.runtime?.onMessage?.addListener(handleRuntimeMessage)
  // Re-render whenever the user switches tabs. The popup itself usually
  // closes on tab switch, but if it lives inside a side panel (or stays
  // pinned via Chrome's sidePanel API) the listener keeps content fresh.
  chrome.tabs?.onActivated?.addListener(handleTabActivated)
})

onUnmounted(() => {
  stopLoadingAnimation()
  if (!hasChromeRuntime) return
  chrome.storage?.onChanged?.removeListener(handleStorageChange)
  chrome.runtime?.onMessage?.removeListener(handleRuntimeMessage)
  chrome.tabs?.onActivated?.removeListener(handleTabActivated)
})
</script>

<template>
  <div class="container">
    <header>
      <h1>AI Comment Summarizer</h1>

      <!-- Header action cluster: optional Clear (only in result
           state) + Settings gear with a state-aware notification
           dot. The dot replaces the old standalone "!" badge — one
           less icon to parse, but the same alert signal: a small
           red dot pinned to the gear's top-right when 0 of N
           auto-start platforms are enabled. Hovering the gear
           reveals the count via a custom tooltip; the title
           attribute is kept off the gear so the browser's native
           tooltip doesn't double-render. -->
      <div class="header-actions">
        <button
          v-if="hasInsights"
          type="button"
          class="header-icon-btn header-clear"
          aria-label="Clear analysis result"
          @click="resetAnalysisState"
        >
          <svg viewBox="0 0 20 20" width="14" height="14" aria-hidden="true">
            <!-- Refresh / reset arc — communicates "wipe and start
                 over" better than a trash icon, which would imply
                 permanent deletion of something the user owns. -->
            <path
              d="M4 10a6 6 0 1 1 1.76 4.24"
              fill="none"
              stroke="currentColor"
              stroke-width="1.6"
              stroke-linecap="round"
            />
            <path
              d="M3 5v4h4"
              fill="none"
              stroke="currentColor"
              stroke-width="1.6"
              stroke-linecap="round"
              stroke-linejoin="round"
            />
          </svg>
          <span class="header-icon-tooltip" role="tooltip">
            Clear analysis
          </span>
        </button>

        <button
          type="button"
          class="header-icon-btn settings-gear"
          :class="{
            active: settingsOpen,
            'has-alert': enabledAutoStartToggleCount === 0
          }"
          :aria-expanded="settingsOpen"
          aria-haspopup="dialog"
          :aria-label="`Settings. Auto-start ${enabledAutoStartToggleCount} of ${totalAutoStartToggleCount} platforms enabled.`"
          @click="settingsOpen ? closeSettings() : openSettings()"
        >
          <svg viewBox="0 0 20 20" width="16" height="16" aria-hidden="true">
            <path
              d="M10 6.5a3.5 3.5 0 1 0 0 7 3.5 3.5 0 0 0 0-7Zm7.46 3a7.49 7.49 0 0 0-.18-1.6l1.62-1.27a.4.4 0 0 0 .1-.5l-1.54-2.66a.4.4 0 0 0-.48-.18l-1.91.77a7.5 7.5 0 0 0-2.77-1.6l-.29-2.03a.4.4 0 0 0-.4-.34h-3.08a.4.4 0 0 0-.4.34l-.29 2.03a7.5 7.5 0 0 0-2.77 1.6l-1.91-.77a.4.4 0 0 0-.48.18L1.16 6.13a.4.4 0 0 0 .1.5L2.88 7.9a7.49 7.49 0 0 0 0 3.2L1.26 12.37a.4.4 0 0 0-.1.5l1.54 2.66a.4.4 0 0 0 .48.18l1.91-.77a7.5 7.5 0 0 0 2.77 1.6l.29 2.03a.4.4 0 0 0 .4.34h3.08a.4.4 0 0 0 .4-.34l.29-2.03a7.5 7.5 0 0 0 2.77-1.6l1.91.77a.4.4 0 0 0 .48-.18l1.54-2.66a.4.4 0 0 0-.1-.5l-1.62-1.27c.12-.52.18-1.06.18-1.6Z"
              fill="none"
              stroke="currentColor"
              stroke-width="1.4"
              stroke-linejoin="round"
            />
          </svg>
          <!-- Notification dot. Only paints when zero auto-start
               platforms are enabled (the alert state inherited from
               the old standalone "!" badge). Other states show no
               decoration — the gear stays clean. -->
          <span
            v-if="enabledAutoStartToggleCount === 0"
            class="settings-gear-dot"
            aria-hidden="true"
          ></span>
          <span class="header-icon-tooltip" role="tooltip">
            Settings
            <span class="header-icon-tooltip-sub">
              Auto-start: {{ enabledAutoStartToggleCount }} / {{ totalAutoStartToggleCount }}
            </span>
          </span>
        </button>
      </div>
    </header>

    <SettingsDrawer
      :open="settingsOpen"
      :generic-auto-start="genericAutoStart"
      :platform-auto-start="platformAutoStart"
      :adapted-platforms="ADAPTED_PLATFORMS"
      @close="closeSettings"
      @toggle-generic="toggleGenericAutoStart"
      @toggle-platform="togglePlatformAutoStart"
      @toggle-master="togglePlatformsMaster"
    />

    <!--
      `empty-main` is the fixed 340px-min slim-layout for the InitialState
      (idle, before any analysis). It must NOT apply to LoadingState /
      CancelledState — those cards are taller than 340px (spinner + multi-
      line headline/detail + progress bar + hint banner ≈ 350+px) and the
      `flex: 0` on .empty-main overrides the standard `flex: 1` on main,
      forcing internal overflow and the popup-wide scrollbar users
      reported at every loading percentage. Excluding isLoading and
      showCancelledState lets <main> stretch to the natural flex slice for
      those cards while preserving the slim layout when InitialState is
      what's actually on screen.
    -->
    <main :class="{
      'empty-main':
        !hasInsights
        && !showNoCommentsState
        && !showGenericErrorState
        && !isLoading
        && !showCancelledState
    }">
      <!--
        Restored-from-cache hint. Shown only when the popup is rendering a
        snapshot pulled from the URL-keyed TTL cache (i.e. the user re-opened
        the same URL within URL_CACHE_TTL_MS after the original tab closed).
        The user can still re-run the analysis via the regular button —
        triggering a new analysis simply overwrites the cached snapshot.
      -->
      <div
        v-if="isShowingCachedResult && hasInsights"
        class="cached-banner"
        role="status"
      >
        <span class="cached-icon" aria-hidden="true">⏱</span>
        Showing a recent cached analysis for this URL.
      </div>

      <!--
        LinkedIn /feed/ auto-locate hint. The backend rewrote a /feed/ URL
        to the canonical post URL of whichever card the user expanded
        comments on (see scrape_deep's `linkedin_synthesized_post_url`
        diagnostic). Telling the user upfront avoids the confusion of "I
        was on a busy feed but only got results for one post" and signals
        that the auto-located URL — visible on hover — is the one they
        could have copied manually with "Copy link to post".
      -->
      <div
        v-if="hasInsights && insights.linkedinSynthesizedPostUrl"
        class="auto-located-banner"
        role="status"
        :title="insights.linkedinSynthesizedPostUrl"
      >
        <span class="auto-located-icon" aria-hidden="true">🎯</span>
        Auto-located the post you opened — analysis is for that single thread.
      </div>

      <LoadingState
        v-if="isLoading"
        :currentLoadingMsg="currentLoadingMsg"
        :currentStep="currentStep"
        :currentDetail="currentDetail"
        :progressPercent="progressPercent"
        :loadedCommentCount="loadedCommentCount"
        :backendCommentCount="backendCommentCount"
      />

      <NoCommentsState
        v-else-if="showNoCommentsState"
        :reasonMessage="errorMsg"
        :deepDisabled="!!deepAnalysisBlockReason"
        :deepDisabledReason="deepAnalysisBlockReason"
        @retry-basic="handleAnalyze"
        @deep-analysis="handleDeepAnalyze"
      />

      <ErrorState
        v-else-if="showGenericErrorState"
        :errorCode="errorCode"
        :errorMsg="errorMsg"
        :deepDisabled="!!deepAnalysisBlockReason"
        :deepDisabledReason="deepAnalysisBlockReason"
        @retry-basic="handleAnalyze"
        @deep-analysis="handleDeepAnalyze"
        @clear="resetAnalysisState"
      />

      <CancelledState
        v-else-if="showCancelledState"
      />

      <div v-else-if="hasInsights" class="data-state">
        <!-- Sentiment card. Replaces the old "Core Summary" wrapper that
             held a redundant header above an immediate sub-header — the
             SentimentGauge now carries its own hero strip (score + mood
             pill) so an outer title would just duplicate it. -->
        <section
          v-if="insights.sentiment"
          class="card sentiment-card"
        >
          <SentimentGauge
            :sentimentScore="insights.sentiment.score"
            :sentimentDistribution="insights.sentiment.distribution"
            :weightedScore="insights.sentiment.weightedScore"
          />

          <!-- Single-line KPI strip: comments + validity + mode. Each
               metric used to be its own paragraph with mismatched colors
               (blue / green / nothing), which read as three competing
               "important" signals. Inline-with-dividers keeps everything
               at the same visual weight while staying scannable. -->
          <div
            v-if="analyzedCommentCount > 0 || isDeepResult"
            class="kpi-row"
          >
            <span v-if="analyzedCommentCount > 0" class="kpi-item">
              <span class="kpi-num">{{ analyzedCommentCount }}</span>
              <span class="kpi-label">{{ analyzedCommentCount === 1 ? 'comment' : 'comments' }}</span>
              <!-- Coverage tooltip: only renders when the backend surfaces
                   a vendor breakdown AND there's a real gap to explain
                   (computed in `coverageBreakdown`). On first appearance
                   the icon pulses once via the `coverage-pulse` class to
                   surface its existence — extension popups have a hard
                   discoverability problem with subtle (i) icons. -->
              <span
                v-if="coverageBreakdown"
                class="coverage-tooltip-host coverage-pulse"
                tabindex="0"
                aria-label="Review coverage breakdown"
              >
                <span class="coverage-tooltip-icon" aria-hidden="true">i</span>
                <span class="coverage-tooltip" role="tooltip">
                  <span class="coverage-row">
                    <span class="coverage-num">{{ coverageBreakdown.withText }}</span>
                    with written feedback
                  </span>
                  <span class="coverage-row">
                    <span class="coverage-num">{{ coverageBreakdown.ratingsOnly }}</span>
                    rating-only (no text)
                  </span>
                  <span class="coverage-divider"></span>
                  <span class="coverage-row coverage-total">
                    <span class="coverage-num">{{ coverageBreakdown.total }}</span>
                    total reviews on this product
                  </span>
                </span>
              </span>
            </span>

            <span
              v-if="isDeepResult && insights.sentiment.validity"
              class="kpi-chip"
              :title="validityTooltip"
            >
              {{ insights.sentiment.validity }}
            </span>

            <span
              v-if="isDeepResult"
              class="kpi-chip kpi-chip-brand"
              title="Deep analysis was used for this run"
            >
              Deep
            </span>
          </div>
        </section>

        <!-- Summary card. Layered summary-first reading flow: the
             SentimentGauge above is the at-a-glance verdict, this is
             the supporting paragraph immediately below it. Always
             rendered in full — the previous 3-line clamp + Show more
             toggle hid the most useful content behind a click that
             users routinely missed, especially right after a
             loading→done layout settle when the toggle wouldn't even
             surface (popup-resize race). Removing it simplifies the
             reading flow. -->
        <section class="card summary-card">
          <h3 class="card-title">Summary</h3>
          <p class="summary-text">{{ insights.summary }}</p>
        </section>

        <GoldenCommentsSection
          :comments="insights.goldenComments"
          :expandedComments="expandedComments"
          :overflowingComments="overflowingComments"
          @toggle-comment="toggleComment"
          @section-expanded="checkCommentOverflow"
        />

        <!-- Deep-Analysis upsell card. The whole card is the CTA —
             clicking anywhere triggers handleDeepAnalyze, which is
             also wired to the footer's "Deep Comment Analysis"
             button. Two rows: brand-color headline (✨ More with
             Deep Analysis) and a slim subline listing the three
             deep-only views with a trailing arrow. We deliberately
             skip an inner blue CTA button — the footer button is the
             primary action; this card is a discoverability hint. -->
        <button
          v-if="!isDeepResult"
          type="button"
          class="card upsell-card"
          :disabled="!!deepAnalysisBlockReason"
          :title="deepAnalysisBlockReason"
          @click="handleDeepAnalyze"
        >
          <span class="upsell-title">
            <span class="upsell-spark" aria-hidden="true">✨</span>
            More with Deep Analysis
          </span>
          <span class="upsell-row">
            <span class="upsell-features">
              Trends <span class="upsell-sep" aria-hidden="true">·</span>
              Audience <span class="upsell-sep" aria-hidden="true">·</span>
              Behavior
            </span>
            <span class="upsell-arrow" aria-hidden="true">→</span>
          </span>
          <span
            v-if="deepAnalysisBlockReason"
            class="upsell-block-hint"
          >
            {{ deepAnalysisBlockReason }}
          </span>
        </button>

        <DeepInsightSection
          v-if="isDeepResult"
          :behavior="insights.behavior"
        />
      </div>

      <InitialState v-else />
    </main>

    <footer>
      <div v-if="isLoading" class="footer-actions">
        <button
          @click="handleCancelAnalysis"
          class="btn-danger"
          :disabled="isCancelling"
        >
          {{ isCancelling ? 'Cancelling...' : 'Cancel Analysis' }}
        </button>
      </div>

      <!--
        Result state intentionally renders an empty branch — Clear
        moved to the header icon, Deep CTA lives in the upsell card.
        The explicit `v-else-if="hasInsights"` is load-bearing: a
        bare HTML comment here is NOT a branch, so result state
        would otherwise fall through to the `v-else` below and
        re-render "Analyze Current Page" beneath the upsell card.
      -->
      <template v-else-if="hasInsights"></template>

      <div v-else-if="showCancelledState" class="footer-actions">
        <button
          @click="handleAnalyze"
          class="btn-primary"
        >
          Analyze Current Page
        </button>
      </div>

      <div v-else class="footer-block">
        <!--
          Hide the "Analyze Current Page" button when an empty-/error-state
          card is on screen — those cards already render their own
          "Retry Basic Analysis" + "Deep Comment Analysis" actions, and the
          extra footer button was a visual duplicate.
        -->
        <div
          v-if="!showNoCommentsState && !showGenericErrorState"
          class="footer-actions"
        >
          <button
            @click="handleAnalyze"
            class="btn-primary"
            :disabled="isLoading"
          >
            {{ isLoading ? 'AI Analyzing...' : 'Analyze Current Page' }}
          </button>
        </div>
      </div>
    </footer>
  </div>
</template>

<style scoped>
.container {
  /* position: relative so the SettingsDrawer's absolutely-positioned
     overlay anchors to the popup's content box (full popup cover). */
  position: relative;
  width: 400px;
  /* No `min-height`: the popup auto-sizes to content per state. Idle
     (InitialState) is the smallest at ~390px; loading and error
     states pick up their card's natural height; the data-state caps
     at max-height and scrolls internally. Previously a 500px floor
     left ~100px of dead space below the InitialState's tip card. */
  max-height: 550px;
  display: flex;
  flex-direction: column;
  /* Allow the whole popup to scroll vertically when content exceeds
     550px (e.g. a long Deep result). The popup's html/body still
     hard-clips at 550px; this lets the container itself scroll so
     every control stays reachable. */
  overflow-y: auto;
  background-color: var(--color-bg-page);
  color: var(--color-text-primary);
  /* Inherit the system-UI stack from style.css instead of hard-pinning
     'Inter' (which Chrome doesn't actually ship — falling back to the
     default sans-serif anyway). */
  padding: var(--space-3) var(--space-2) var(--space-2);
  box-sizing: border-box;
  border: 1px solid var(--color-border-default);
  border-radius: 10px;
}

/* InitialState (idle) sits in <main> sized to its content. We need
   `flex: none` (= 0 0 auto) rather than `flex: 0` (= 0 1 0%) — the
   latter sets flex-basis to 0%, which collapses the card to zero
   height when there's no min-height floor, hiding the InitialState
   entirely. `auto` basis preserves the card's natural content
   height; `flex-grow: 0` keeps <main> from stretching to absorb any
   leftover popup space. */
.empty-main {
  flex: none;
}

main {
  flex: 1;
  /* Flex items default to min-height: auto, which makes <main> grow to
     fit its descendants instead of being capped by `flex: 1`. The
     LoadingState card asks for `min-height: 100%` to vertically centre
     itself, and without `min-height: 0` here that propagates upward —
     <main> exceeds its slice of the 550px popup, the container then
     scrolls, and the Cancel button gets pushed below the visible
     area. Setting min-height: 0 lets flex actually constrain <main>
     to the leftover space; LoadingState still centres inside the
     constrained box because `min-height: 100%` resolves against the
     now-fixed parent. */
  min-height: 0;
  overflow-y: auto;
  box-sizing: border-box;
  padding: 0 0 4px 0;
}

header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
  border-bottom: 1px solid var(--color-border-default);
  padding-bottom: 6px;
}

footer {
  border-bottom: none;
  box-shadow: none;
  margin-bottom: 0;
}

.footer-actions {
  display: flex;
  gap: var(--space-2);
  margin-top: 10px;
  margin-bottom: 0;
}

.footer-actions button {
  flex: 1;
  display: block;
}

.data-state,
.error-state {
  box-sizing: border-box;
}

h1 {
  font-size: 18px;
  margin: 0;
  color: var(--color-brand);
  letter-spacing: -0.01em;
}

/* Default `h3` styling — the in-section card titles (Summary, etc.).
   The vertical brand-blue accent bar on the left used to be the visual
   marker for "this is a section header"; with the new card-based layout
   the heading sits on its own card so the accent bar is redundant. */
h3 {
  font-size: var(--fs-title);
  margin: 0 0 var(--space-2) 0;
  color: var(--color-text-primary);
  font-weight: var(--fw-bold);
  letter-spacing: -0.01em;
}

.card {
  background: var(--color-bg-card);
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-md);
  padding: var(--space-3);
  margin-bottom: var(--space-3);
  box-shadow: var(--shadow-card);
}

.card-title {
  margin: 0 0 var(--space-3);
  font-size: var(--fs-title);
  font-weight: var(--fw-bold);
  color: var(--color-text-primary);
  letter-spacing: -0.01em;
}

/* ─── Sentiment card ────────────────────────────────────────────────── */
.sentiment-card {
  /* Reset the old .summary-section split — now a single self-contained
     card with consistent padding. */
}

/* ─── KPI strip: 1 inline line of metric tokens ─────────────────────── */
.kpi-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-2) var(--space-3);
  margin-top: var(--space-3);
  padding-top: var(--space-3);
  border-top: 1px solid var(--color-border-default);
  font-size: var(--fs-body-sm);
  color: var(--color-text-muted);
}

.kpi-item {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.kpi-num {
  font-size: var(--fs-body);
  font-weight: var(--fw-bold);
  color: var(--color-text-primary);
  letter-spacing: -0.01em;
}

.kpi-label {
  /* Plain muted label — `kpi-num` already carries the visual weight. */
}

/* Status chips: short capitalized state tokens (e.g. "Mixed Validity",
   "Deep"). Default is a muted gray pill so it doesn't fight with the
   sentiment-mood pill colored by the gauge above. The brand-tinted
   variant is reserved for the analysis-mode marker so users can tell
   at a glance whether they're looking at deep vs basic results. */
.kpi-chip {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: var(--radius-pill);
  background: var(--color-state-neutral-bg);
  color: var(--color-state-neutral-text);
  font-size: var(--fs-caption);
  font-weight: var(--fw-medium);
  letter-spacing: 0.02em;
  white-space: nowrap;
}

.kpi-chip-brand {
  background: var(--color-state-info-bg);
  color: var(--color-state-info-text);
}

/* ─── Coverage tooltip ───────────────────────────────────────────────────
   Renders next to "N comments" inside the KPI strip when the backend
   surfaces vendor review-breakdown stats (e.g. BV API: 18 with text / 45
   rating-only / 63 total). CSS-only hover-and-focus visibility — no Vue
   reactivity for the open/close state. Tooltip is positioned ABOVE the
   icon so it doesn't get clipped by the popup's bottom edge. */
.coverage-tooltip-host {
  position: relative;
  display: inline-block;
  margin-left: 2px;
  vertical-align: middle;
  outline: none;
}

.coverage-tooltip-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 15px;
  height: 15px;
  border-radius: 50%;
  background: var(--color-brand-soft);
  color: var(--color-brand);
  font-size: 10px;
  font-weight: 700;
  font-style: italic;
  font-family: Georgia, "Times New Roman", serif;
  line-height: 1;
  cursor: help;
  user-select: none;
  transition: background 0.15s ease, color 0.15s ease, transform 0.15s ease;
}

.coverage-tooltip-host:hover .coverage-tooltip-icon,
.coverage-tooltip-host:focus-visible .coverage-tooltip-icon {
  background: var(--color-brand);
  color: #ffffff;
  transform: scale(1.05);
}

/* First-time pulse: a brief 2-cycle "look at me" pulse the moment the
   results render. Caps at 2 iterations so it doesn't keep distracting
   long after the user has noticed. The :hover state interrupts it
   gracefully — the icon expands further and the keyframe pause matches
   visually. Users with `prefers-reduced-motion` are respected by the
   media query below. */
.coverage-pulse .coverage-tooltip-icon {
  animation: coverageIconPulse 1.4s ease-in-out 2;
}

.coverage-pulse:hover .coverage-tooltip-icon,
.coverage-pulse:focus-within .coverage-tooltip-icon {
  animation: none;
}

@keyframes coverageIconPulse {
  0%, 100% {
    box-shadow: 0 0 0 0 rgba(37, 99, 235, 0.0);
  }
  50% {
    box-shadow: 0 0 0 5px rgba(37, 99, 235, 0.18);
  }
}

@media (prefers-reduced-motion: reduce) {
  .coverage-pulse .coverage-tooltip-icon {
    animation: none;
  }
}

.coverage-tooltip {
  position: absolute;
  bottom: calc(100% + 8px);
  left: 50%;
  transform: translateX(-50%);
  min-width: 180px;
  padding: 10px 12px;
  background: var(--color-text-primary);
  color: var(--color-bg-page);
  border-radius: var(--radius-md);
  box-shadow: var(--shadow-tooltip);
  font-size: var(--fs-caption);
  font-weight: var(--fw-regular);
  font-style: normal;
  line-height: 1.45;
  text-align: left;
  white-space: normal;
  visibility: hidden;
  opacity: 0;
  pointer-events: none;
  transition: opacity 0.15s ease;
  z-index: 20;
}

/* Speech-bubble arrow pointing down to the icon. */
.coverage-tooltip::after {
  content: "";
  position: absolute;
  top: 100%;
  left: 50%;
  transform: translateX(-50%);
  border: 5px solid transparent;
  border-top-color: var(--color-text-primary);
}

.coverage-tooltip-host:hover .coverage-tooltip,
.coverage-tooltip-host:focus-visible .coverage-tooltip {
  visibility: visible;
  opacity: 1;
}

.coverage-row {
  display: flex;
  align-items: baseline;
  gap: 6px;
  margin: 0;
  padding: 2px 0;
  color: var(--color-border-default);
}

.coverage-num {
  flex: 0 0 auto;
  min-width: 24px;
  text-align: right;
  font-weight: var(--fw-bold);
  color: #ffffff;
}

.coverage-divider {
  display: block;
  height: 1px;
  margin: 6px 0 4px;
  background: rgba(255, 255, 255, 0.15);
}

.coverage-total {
  font-weight: var(--fw-medium);
  color: var(--color-bg-stripe);
}

p {
  font-size: var(--fs-body);
  line-height: 1.5;
  margin: 4px 0;
}

/* Summary card paragraph. Always rendered in full — the previous
   3-line -webkit-line-clamp + Show more toggle was removed so the
   abstract reads cleanly without an extra interaction. */
.summary-card .summary-text {
  margin: 0;
  color: var(--color-text-secondary);
  line-height: 1.55;
}

/* ─── App-level full-width buttons ──────────────────────────────────
   These are distinct from BaseStateCard's `.btn-primary/.btn-secondary`
   (which are flex:1 within an actions row); these versions are 100%
   width and live in the main popup chrome (header CTAs, footer
   buttons). Same color palette via tokens, different layout. */
.btn-primary {
  width: 100%;
  background-color: var(--color-brand);
  color: #ffffff;
  border: none;
  padding: 10px;
  border-radius: var(--radius-sm);
  font-weight: var(--fw-bold);
  cursor: pointer;
  transition: background 0.2s;
}

.btn-primary:hover:not(:disabled) {
  background-color: var(--color-brand-hover);
}

.btn-primary:disabled {
  background-color: #93c5fd;
  cursor: not-allowed;
}

.error-state {
  text-align: center;
  padding: 40px 0;
  font-size: var(--fs-title);
  color: var(--color-danger);
  font-weight: var(--fw-bold);
}

/* ─── Deep-Analysis upsell card ──────────────────────────────────────
   Two-line clickable hint — the whole card is the CTA, calling the
   same handler as the footer's "Deep Comment Analysis" button. We
   deliberately do NOT render an inner blue button here: that would
   duplicate the footer's primary action and split user attention.
   Instead the card sits as a low-weight discoverability surface,
   preview-only, with a hover affordance (lift + arrow shift). */
.upsell-card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  width: 100%;
  text-align: left;
  border-color: var(--color-brand-soft);
  background: var(--color-state-info-bg);
  cursor: pointer;
  font: inherit;
  transition: background-color 0.15s ease, border-color 0.15s ease,
              transform 0.15s ease, box-shadow 0.15s ease;
}

.upsell-card:hover:not(:disabled) {
  background: var(--color-bg-card);
  border-color: var(--color-brand);
  transform: translateY(-1px);
  box-shadow: 0 4px 10px rgba(37, 99, 235, 0.08);
}

.upsell-card:hover:not(:disabled) .upsell-arrow {
  transform: translateX(3px);
  color: var(--color-brand);
}

.upsell-card:focus-visible {
  outline: 2px solid var(--color-brand);
  outline-offset: 2px;
}

.upsell-card:disabled {
  cursor: not-allowed;
  opacity: 0.6;
}

.upsell-title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: var(--fs-body-sm);
  font-weight: var(--fw-bold);
  color: var(--color-brand);
  letter-spacing: -0.005em;
}

.upsell-spark {
  font-size: 13px;
  line-height: 1;
  /* Sparkle emoji renders slightly low — nudge it up so it sits on
     the same baseline as the headline text. */
  transform: translateY(-0.5px);
}

.upsell-row {
  display: inline-flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.upsell-features {
  font-size: var(--fs-caption);
  color: var(--color-text-secondary);
  letter-spacing: 0.005em;
}

.upsell-sep {
  margin: 0 4px;
  color: var(--color-text-muted);
}

.upsell-arrow {
  flex: 0 0 auto;
  color: var(--color-text-muted);
  font-size: 14px;
  line-height: 1;
  transition: transform 0.15s ease, color 0.15s ease;
}

.upsell-block-hint {
  margin-top: 6px;
  font-size: var(--fs-caption);
  color: var(--color-text-muted);
  line-height: 1.4;
}

.btn-secondary {
  width: 100%;
  background-color: var(--color-border-default);
  color: var(--color-text-primary);
  border: none;
  padding: 10px;
  border-radius: var(--radius-sm);
  font-weight: var(--fw-bold);
  cursor: pointer;
  transition: background 0.2s;
}

.btn-secondary:hover {
  background-color: var(--color-border-strong);
}

.btn-danger {
  width: 100%;
  background-color: var(--color-danger);
  color: #ffffff;
  border: none;
  padding: 10px;
  border-radius: var(--radius-sm);
  font-weight: var(--fw-bold);
  cursor: pointer;
  transition: background 0.2s;
}

/* Slightly darker red on hover/disabled for contrast against the
   default `--color-danger` background. Hardcoded because it's a
   one-off variant that doesn't earn its own token. */
.btn-danger:hover {
  background-color: #b91c1c;
}

.btn-danger:disabled {
  background-color: #b91c1c;
  cursor: wait;
  opacity: 0.8;
}

.footer-block {
  margin-top: 10px;
}

/* ─── Header action cluster ───────────────────────────────────────────
   Right-side cluster in the popup header: optional Clear (result
   state only) + Settings gear. Both buttons share the same chrome
   via .header-icon-btn so the cluster reads as a single "popup
   utilities" group; per-button extras (gear hover-rotate, gear
   notification dot) attach via .settings-gear / .has-alert. */
.header-actions {
  display: inline-flex;
  align-items: center;
  gap: 2px;
}

.header-icon-btn {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  padding: 0;
  background: none;
  border: none;
  border-radius: var(--radius-md);
  color: var(--color-text-muted);
  cursor: pointer;
  outline: none;
  transition: background-color 0.15s ease, color 0.15s ease;
}

.header-icon-btn:hover {
  background: var(--color-bg-stripe);
  color: var(--color-text-primary);
}

.header-icon-btn:focus-visible {
  outline: 2px solid var(--color-brand);
  outline-offset: 2px;
  background: var(--color-bg-stripe);
  color: var(--color-text-primary);
}

/* Settings gear: small visual flourish on hover (slight rotate of
   just the SVG — not the whole button — so the absolute-positioned
   notification dot and tooltip stay put) and an "active" tint when
   the drawer is open. */
.settings-gear svg {
  transition: transform 0.2s ease;
}

.settings-gear:hover svg {
  transform: rotate(20deg);
}

.settings-gear.active {
  background: var(--color-brand-soft);
  color: var(--color-brand);
}

/* Notification dot. 8×8 red circle pinned to the gear's top-right
   corner, with a thin background-colored ring so it stays visible
   over hover/active backgrounds. Kept absolute-positioned so the
   rotate-on-hover transform on .settings-gear carries the dot
   along; resetting the rotation here would otherwise leave the dot
   at a different angle than the gear. */
.settings-gear-dot {
  position: absolute;
  top: 4px;
  right: 4px;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--color-danger);
  box-shadow: 0 0 0 2px var(--color-bg-page);
  pointer-events: none;
}

/* Shared tooltip used by both header icon buttons. Anchored to the
   button's right edge so the bubble fits inside the 400px popup
   when the cluster sits at the header's right slot. */
.header-icon-tooltip {
  position: absolute;
  top: calc(100% + 6px);
  /* Anchor flush with the popup's right border. The container has
     padding-right: var(--space-2) (8px), and the gear sits at the
     right edge of that padded content area, so a -8px right offset
     pulls the tooltip's right edge out to the popup border line —
     "Settings" reads as a corner-anchored bubble instead of one
     floating off the gear. */
  right: -8px;
  white-space: nowrap;
  padding: 6px 10px;
  background: var(--color-text-primary);
  color: var(--color-bg-page);
  border-radius: var(--radius-md);
  box-shadow: var(--shadow-tooltip);
  font-size: var(--fs-caption);
  font-weight: var(--fw-regular);
  line-height: 1.4;
  text-align: left;
  visibility: hidden;
  opacity: 0;
  pointer-events: none;
  transition: opacity 0.15s ease;
  z-index: 25;
}

.header-icon-tooltip::after {
  content: "";
  position: absolute;
  bottom: 100%;
  /* Keep the arrow under the icon's center: tooltip's right edge is
     now 8px past the icon's right edge, and the icon is 28px wide,
     so the gear center is 14 + 8 = 22px from the tooltip's right
     edge. */
  right: 22px;
  border: 5px solid transparent;
  border-bottom-color: var(--color-text-primary);
}

.header-icon-tooltip-sub {
  display: block;
  margin-top: 2px;
  font-size: 10px;
  color: rgba(255, 255, 255, 0.7);
  font-variant-numeric: tabular-nums;
}

.header-icon-btn:hover .header-icon-tooltip,
.header-icon-btn:focus-visible .header-icon-tooltip {
  visibility: visible;
  opacity: 1;
}

@media (prefers-reduced-motion: reduce) {
  .switch-track,
  .switch-thumb,
  .header-icon-btn,
  .settings-gear svg {
    transition: none;
  }
  .settings-gear:hover svg {
    transform: none;
  }
}

/* ─── iOS-style toggle switch ────────────────────────────────────────────
   Markup contract:
     <label class="switch" :class="{ on }">
       <input type="checkbox" />          ← visually hidden, keeps semantics
       <span class="switch-track">
         <span class="switch-thumb"></span>
       </span>
     </label>
   The .on class drives the colored state (set in the template based on
   the bound value) so we don't depend on :has() for older Chromium. */
.switch {
  position: relative;
  display: inline-flex;
  flex: 0 0 auto;
  width: 32px;
  height: 18px;
  cursor: pointer;
  user-select: none;
  -webkit-tap-highlight-color: transparent;
}

.switch input {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  margin: 0;
  opacity: 0;
  cursor: pointer;
}

.switch-track {
  flex: 1;
  display: block;
  position: relative;
  background: var(--color-border-strong);
  border-radius: var(--radius-pill);
  transition: background-color 0.2s ease;
}

.switch-thumb {
  position: absolute;
  top: 2px;
  left: 2px;
  width: 14px;
  height: 14px;
  background: #ffffff;
  border-radius: 50%;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.18), 0 1px 3px rgba(0, 0, 0, 0.08);
  transition: transform 0.2s cubic-bezier(0.4, 0.0, 0.2, 1),
              box-shadow 0.2s ease;
}

.switch.on .switch-track {
  background: var(--color-brand);
}

.switch.on .switch-thumb {
  transform: translateX(14px);
}

/* Mixed state — used for the "Adapted platforms" master switch when
   some (but not all) sub-platforms are on. Visually communicates "this
   isn't a clean on or off; clicking will set everything to ON". The
   thumb sits centred and the track shows a brand-tinted left half
   bleeding into the neutral right half. */
.switch.mixed .switch-track {
  background: linear-gradient(
    to right,
    var(--color-brand) 0%,
    var(--color-brand) 50%,
    var(--color-border-strong) 50%,
    var(--color-border-strong) 100%
  );
}

.switch.mixed .switch-thumb {
  transform: translateX(7px);
}

.switch-sm.mixed .switch-thumb {
  transform: translateX(6px);
}

/* Hover + focus polish. We can't style the visually-hidden input directly
   for a focus ring around the track, so we project :focus-visible up onto
   the .switch wrapper via :focus-within. */
.switch:hover .switch-track {
  background: #b8c0cc;
}

.switch.on:hover .switch-track {
  background: var(--color-brand-hover);
}

.switch:focus-within .switch-track {
  box-shadow: 0 0 0 3px rgba(37, 99, 235, 0.22);
}

.switch:active .switch-thumb {
  /* Slight thumb stretch on press — purely tactile feedback. */
  width: 16px;
}

/* Compact variant used inside the platform list — same visual language,
   one notch smaller so the dense list breathes. */
.switch-sm {
  width: 28px;
  height: 16px;
}

.switch-sm .switch-thumb {
  width: 12px;
  height: 12px;
}

.switch-sm.on .switch-thumb {
  transform: translateX(12px);
}

.switch-sm:active .switch-thumb {
  width: 14px;
}

.cached-banner {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 10px;
  margin-bottom: 8px;
  font-size: 11px;
  color: #6b7280;
  background: #f3f4f6;
  border: 1px solid #e5e7eb;
  border-radius: 6px;
}

.cached-icon {
  font-size: 13px;
}

/* Distinct from .cached-banner — that's a passive "you're seeing old
   data" notice (grey); this is an active "we did something on your
   behalf" notice (brand-tinted info palette). Sharing the layout but
   diverging on colour keeps both readable when, rarely, both fire on
   the same render. */
.auto-located-banner {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 10px;
  margin-bottom: 8px;
  font-size: 11px;
  color: var(--color-state-info-text);
  background: var(--color-state-info-bg);
  /* No dedicated info-border token in the design system — using the
     default border keeps the banner from drifting visually if the info
     palette is retuned later. The bg + text tokens are info-coloured;
     the border is intentionally neutral so it doesn't double-saturate. */
  border: 1px solid var(--color-border-default);
  border-radius: 6px;
}

.auto-located-icon {
  font-size: 13px;
}
</style>
