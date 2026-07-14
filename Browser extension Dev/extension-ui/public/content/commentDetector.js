// ----------------------------------------------------
// Auto-start comment detector — content script.
//
// Why a content script (vs the existing `inspectLoadedComments` injection)?
//   The existing inspector is invoked imperatively during performAnalysis. We
//   need detection to run *passively, on every page*, so the moment comments
//   become visible we can fire the analysis without the user clicking.
//
// Behaviour summary:
//   1. On page load, look up the platform detector for this URL. If none has
//      autoStart=true (e.g. plain blog) AND the user hasn't opted into
//      generic auto-start via chrome.storage.sync, exit silently.
//   2. Set up a debounced MutationObserver scoped to body. Whenever DOM
//      changes settle, count nodes matching any of the platform selectors.
//      If count crosses the platform's threshold, dispatch one
//      COMMENTS_DETECTED runtime message to background.js.
//   3. Track URL via popstate / pushState patches so SPA route changes (e.g.
//      YouTube next-video) reset the "has fired" guard, allowing the next
//      page to auto-start as well.
//   4. Once we've fired for the current URL, stop observing — background.js
//      already has the signal, observing further would just be wasted work.
//
// Cancellation respect (Q5): we never fire more than once per URL. If the
// user cancels, background.js refuses to re-start the analysis even if we
// were to fire again — but the per-URL guard ensures we don't even bother.
// ----------------------------------------------------

(() => {
  // Avoid re-injecting the script if Chrome already loaded it (e.g. on
  // sub-frames or re-navigation within the same document).
  if (window.__aiCommentDetectorInstalled) return;
  window.__aiCommentDetectorInstalled = true;

  // Detail-page path tests. These guard against false positives on
  // aggregator pages (X timelines, YouTube channel home, Reddit subreddit
  // landings) where comment-shaped DOM nodes exist but are unrelated
  // top-level posts. Without these, X /home would auto-fire using random
  // feed tweets as if they were replies to one tweet.
  const isYouTubeDetailPath = ({ hostname, pathname }) => {
    if (hostname.includes("youtu.be") && pathname.length > 1) return true;
    return /^\/(watch$|watch\/|shorts\/|post\/|live\/)/.test(pathname);
  };
  const isXDetailPath = ({ pathname }) => /\/status\/\d+/.test(pathname);
  const isRedditDetailPath = ({ pathname }) => pathname.includes("/comments/");

  const PLATFORM_DETECTORS = [
    // NOTE: detectors are inlined here (rather than imported from a shared
    // module) because MV3 content scripts are not ES modules by default —
    // we'd need "type": "module" in the manifest, which has its own
    // limitations around dynamic import / service workers. This file is
    // the single source of truth for the auto-start detector list.
    {
      key: "youtube",
      match: (loc) =>
        (loc.hostname.includes("youtube.com") || loc.hostname.includes("youtu.be")) &&
        isYouTubeDetailPath(loc),
      selectors: [
        "ytd-comment-thread-renderer",
        "ytd-comment-view-model",
        "ytd-comment-renderer"
      ],
      threshold: 5,
      autoStart: true
    },
    {
      key: "reddit",
      match: (loc) => loc.hostname.includes("reddit.com") && isRedditDetailPath(loc),
      selectors: ["shreddit-comment", "div[data-testid='comment']"],
      threshold: 5,
      autoStart: true
    },
    {
      key: "bilibili",
      match: ({ hostname }) =>
        hostname.includes("bilibili.com") || hostname.includes("b23.tv"),
      selectors: [
        "bili-comment-renderer",
        "bili-comment-thread-renderer",
        ".reply-item",
        ".sub-reply-item",
        ".list-item.reply-wrap",
        ".comment-item",
        ".comment-list .item",
        ".bili-comment-thread-renderer",
        ".bili-comment-renderer",
        "[class*='reply-item']",
        "[class*='comment-item']"
      ],
      threshold: 5,
      autoStart: true
    },
    {
      key: "google_reviews",
      match: ({ hostname, pathname }) =>
        hostname.includes("google.") &&
        pathname.toLowerCase().startsWith("/maps"),
      selectors: ["div[data-review-id]", "div.jftiEf"],
      threshold: 3,
      autoStart: true
    },
    {
      key: "x",
      match: (loc) => {
        const isX =
          loc.hostname === "x.com" ||
          loc.hostname.endsWith(".x.com") ||
          loc.hostname.includes("twitter.com");
        return isX && isXDetailPath(loc);
      },
      selectors: [
        "article[data-testid='tweet']",
        "div[data-testid='cellInnerDiv'] article[role='article']"
      ],
      threshold: 3,
      autoStart: true
    },
    {
      key: "amazon_reviews",
      match: ({ hostname }) => hostname.includes("amazon."),
      selectors: [
        "div[data-hook='review']",
        "li[data-hook='review']",
        "[data-review-id]",
        "[cel_widget_id^='customer_review-']"
      ],
      threshold: 3,
      autoStart: true
    },
    {
      key: "booking_reviews",
      match: ({ hostname }) => hostname.includes("booking.com"),
      selectors: [
        "div[data-testid='review-card']",
        "li[data-testid='review-card']",
        "div[data-testid='review-item']",
        "[data-review-id]"
      ],
      threshold: 3,
      autoStart: true
    },
    {
      key: "generic",
      match: () => true,
      selectors: [
        "[data-testid*='comment' i]",
        "[class*='comment' i]",
        "[id*='comment' i]",
        "article[class*='comment' i]",
        "li[class*='comment' i]",
        "[itemtype*='Comment' i]"
      ],
      threshold: 8,
      autoStart: false
    }
  ];

  const detectPlatform = (loc) => {
    const meta = {
      hostname: (loc?.hostname || "").toLowerCase(),
      pathname: loc?.pathname || "",
      href: loc?.href || ""
    };
    return PLATFORM_DETECTORS.find((entry) => entry.match(meta)) || null;
  };

  const debug = (stage, payload = {}) => {
    try {
      console.debug(`[ai-summarizer-detector][${stage}]`, payload);
    } catch {
      // ignore
    }
  };

  let detector = detectPlatform(location);
  if (!detector) return;

  // Per-URL guard — we only fire COMMENTS_DETECTED once for a given page,
  // regardless of how many DOM mutations happen. SPA route changes reset
  // it (see patchHistoryNavigation below).
  let firedForUrl = "";

  const sumSelectorMatches = (selectors) => {
    let total = 0;
    for (const sel of selectors) {
      try {
        total += document.querySelectorAll(sel).length;
      } catch {
        // Bad selector silently ignored — happens on sites where loose
        // attribute matchers raise CSP errors in older Chromium.
      }
    }
    return total;
  };

  const readGenericAutoStartPreference = () =>
    new Promise((resolve) => {
      try {
        chrome.storage?.sync?.get(
          { autoStartOnGeneric: false },
          (data) => {
            const pref = !!data?.autoStartOnGeneric;
            resolve(pref);
          }
        );
      } catch {
        resolve(false);
      }
    });

  // Per-adapted-platform opt-out. Storage shape:
  //   chrome.storage.sync.autoStartPlatforms = { youtube: true, reddit: false, ... }
  // Missing keys default to enabled — see public/constants/platforms.js for
  // the rationale (adapted platforms have always auto-started; disabling on
  // upgrade would surprise existing users).
  const readPlatformAutoStartEnabled = (platformKey) =>
    new Promise((resolve) => {
      if (!platformKey) {
        resolve(true);
        return;
      }
      try {
        chrome.storage?.sync?.get({ autoStartPlatforms: {} }, (data) => {
          const prefs = data?.autoStartPlatforms;
          if (!prefs || typeof prefs !== "object") {
            resolve(true);
            return;
          }
          const value = prefs[platformKey];
          resolve(value === undefined ? true : !!value);
        });
      } catch {
        resolve(true);
      }
    });

  const sendDetected = (count) => {
    if (firedForUrl === location.href) return;
    firedForUrl = location.href;
    debug("sendDetected", {
      platform: detector?.key,
      count,
      url: location.href
    });
    try {
      chrome.runtime?.sendMessage(
        {
          action: "COMMENTS_DETECTED",
          platform: detector?.key || "generic",
          url: location.href,
          count,
          threshold: detector?.threshold ?? 0
        },
        () => {
          // Drain lastError; a closed background page just means the message
          // didn't go through this time. Next mutation will retry naturally.
          void chrome.runtime?.lastError;
        }
      );
    } catch (error) {
      debug("sendDetected:error", { message: error?.message || String(error) });
    }
  };

  const evaluateOnce = () => {
    if (!detector) return;
    if (firedForUrl === location.href) return;
    const count = sumSelectorMatches(detector.selectors);
    if (count >= detector.threshold) sendDetected(count);
  };

  // Debounce so we don't burn CPU during heavy SPA renders.
  let pendingTimer = null;
  const schedule = () => {
    if (pendingTimer) return;
    pendingTimer = window.setTimeout(() => {
      pendingTimer = null;
      evaluateOnce();
    }, 750);
  };

  let observer = null;

  const startObserving = () => {
    if (observer) return;
    if (!document.body) {
      // body might not exist yet on document_start. Wait for it.
      window.requestAnimationFrame(startObserving);
      return;
    }
    observer = new MutationObserver(() => schedule());
    observer.observe(document.body, {
      childList: true,
      subtree: true
    });
    debug("startObserving", { platform: detector?.key });
    // Run an immediate evaluation in case the DOM was already populated
    // before our observer attached (cached/static pages).
    schedule();
  };

  const stopObserving = () => {
    if (observer) {
      observer.disconnect();
      observer = null;
    }
    if (pendingTimer) {
      window.clearTimeout(pendingTimer);
      pendingTimer = null;
    }
    debug("stopObserving");
  };

  // SPA navigation: patch pushState/replaceState so we can re-arm the
  // per-URL guard when the user moves to a new logical page (e.g. YouTube
  // next video) without a full reload.
  const patchHistoryNavigation = () => {
    const fireUrlChanged = async () => {
      // Reset guards — the new URL is a fresh page from our point of view.
      firedForUrl = "";
      // Re-resolve the platform: the user might have navigated from a
      // YouTube watch page to a Google search result via a same-tab link.
      detector = detectPlatform(location);
      if (!detector) {
        stopObserving();
        return;
      }
      // Re-check the user's auto-start preference for the new platform.
      // SPA navigation across platforms (or out of an enabled platform
      // into a disabled one) should respect the toggle just like a fresh
      // page load would.
      const allowed = await isAutoStartAllowedForCurrentPlatform();
      if (!allowed) {
        stopObserving();
        return;
      }
      startObserving();
      schedule();
    };

    const wrap = (key) => {
      const original = history[key];
      history[key] = function patched(...args) {
        const result = original.apply(this, args);
        try {
          window.dispatchEvent(new Event("ai-summarizer-locationchange"));
        } catch {
          // ignore
        }
        return result;
      };
    };
    try {
      wrap("pushState");
      wrap("replaceState");
    } catch (error) {
      debug("patchHistoryNavigation:error", {
        message: error?.message || String(error)
      });
    }
    window.addEventListener("popstate", fireUrlChanged);
    window.addEventListener("ai-summarizer-locationchange", fireUrlChanged);
  };

  // Single decision helper used by both initial load and SPA route changes.
  // Resolves to `true` if the active detector should run for the current
  // page given the user's preferences (generic opt-in OR adapted-platform
  // toggle).
  const isAutoStartAllowedForCurrentPlatform = async () => {
    if (!detector) return false;
    if (!detector.autoStart) {
      // Generic catch-all — only when the user explicitly opted in.
      return await readGenericAutoStartPreference();
    }
    // Adapted platform — opt-out, default enabled.
    return await readPlatformAutoStartEnabled(detector.key);
  };

  // React to live preference changes from the popup. Toggling a platform
  // off should stop further auto-start mutations on the current tab without
  // a refresh; toggling it back on should re-arm the observer.
  const watchPreferenceChanges = () => {
    try {
      chrome.storage?.onChanged?.addListener((changes, areaName) => {
        if (areaName !== "sync") return;
        if (!changes.autoStartPlatforms && !changes.autoStartOnGeneric) return;
        void isAutoStartAllowedForCurrentPlatform().then((allowed) => {
          if (allowed) {
            // Re-arm: clear the per-URL guard so a fresh evaluation can fire.
            firedForUrl = "";
            startObserving();
            schedule();
          } else {
            stopObserving();
          }
        });
      });
    } catch (error) {
      debug("watchPreferenceChanges:error", {
        message: error?.message || String(error)
      });
    }
  };

  const main = async () => {
    // Always set up the SPA-route hook and preference watcher, even if the
    // initial page is currently disabled — the user may toggle the platform
    // back on, or navigate to a different platform that IS enabled, and we
    // want to react without forcing a reload.
    patchHistoryNavigation();
    watchPreferenceChanges();

    const allowed = await isAutoStartAllowedForCurrentPlatform();
    if (!allowed) {
      debug("autoStartDisabledForPlatform", { platform: detector?.key });
      return;
    }
    startObserving();
  };

  void main();
})();
