// ----------------------------------------------------
// Page bridge helpers
// ----------------------------------------------------
export const grabPageDOM = async (tabId) => {
  try {
    const stripDoctype = (html) =>
      String(html || "").replace(/^\s*<!doctype[^>]*>\s*/i, "");

    const escapeAttribute = (value) =>
      String(value || "")
        .replace(/&/g, "&amp;")
        .replace(/"/g, "&quot;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;");

    const injectBeforeBodyEnd = (html, fragment) => {
      const safeHtml = String(html || "");
      const safeFragment = String(fragment || "");
      if (!safeHtml || !safeFragment) return safeHtml;

      if (/<\/body>/i.test(safeHtml)) {
        return safeHtml.replace(/<\/body>/i, `${safeFragment}\n</body>`);
      }
      return `${safeHtml}\n${safeFragment}`;
    };

    const results = await chrome.scripting.executeScript({
      target: { tabId, allFrames: true },
      func: async () => {
        const normalizeText = (text) =>
          String(text || "").replace(/\s+/g, " ").trim();

        const countMatches = (text, pattern) => (text.match(pattern) || []).length;
        const sleep = (ms) => new Promise((resolve) => window.setTimeout(resolve, ms));

        const withDoctype = (html) => {
          const safeHtml = String(html || "");
          if (!safeHtml) return "";
          return /^<!doctype/i.test(safeHtml) ? safeHtml : `<!DOCTYPE html>\n${safeHtml}`;
        };

        const summarizeHtmlMarkers = (html = "") => ({
          bytes: html.length,
          hasYtdThread: /ytd-comment-thread-renderer/i.test(html),
          hasYtdViewModel: /ytd-comment-view-model/i.test(html),
          hasYtdCommentRenderer: /ytd-comment-renderer/i.test(html),
          hasContentText: /content-text/i.test(html),
          hasYtAttributedString: /yt-attributed-string/i.test(html),
          hasYtInitialData: /ytInitialData/i.test(html),
          hasCommentsSectionId: /id=["']comments["']/i.test(html),
          ytdThreadCount: countMatches(html, /ytd-comment-thread-renderer/gi),
          ytdViewModelCount: countMatches(html, /ytd-comment-view-model/gi),
          ytdCommentRendererCount: countMatches(html, /ytd-comment-renderer/gi),
          contentTextCount: countMatches(html, /content-text/gi),
          ytAttributedStringCount: countMatches(html, /yt-attributed-string/gi)
        });

        const htmlHasYouTubeComments = (markers) =>
          Boolean(
            markers?.hasYtdThread ||
            markers?.hasYtdViewModel ||
            markers?.hasYtdCommentRenderer ||
            markers?.hasContentText
          );

        const collectUniqueTexts = (nodes, textSelector = null, sampleLimit = 5) => {
          const seen = new Set();
          const samples = [];
          let count = 0;

          nodes.forEach((node) => {
            let text = "";
            if (textSelector) {
              const inner = node.querySelector(textSelector);
              text = normalizeText(inner?.innerText || "");
            } else {
              text = normalizeText(node?.innerText || "");
            }

            const key = text.toLowerCase();
            if (key && key.length >= 8 && !seen.has(key)) {
              seen.add(key);
              count += 1;
              if (samples.length < sampleLimit) {
                samples.push(text.slice(0, 160));
              }
            }
          });

          return { count, samples };
        };

        const collectReviewWidgetState = () => {
          const pageText = normalizeText(document.body?.innerText || "");
          const loweredPageText = pageText.toLowerCase();

          const widgetSelectors = [
            "[class*='bv-' i]",
            "[id*='bv-' i]",
            "[data-bv-show]",
            "[data-review-id]",
            "[data-bv-review-id]"
          ];

          const widgetDetected =
            loweredPageText.includes("bazaarvoice") ||
            loweredPageText.includes("authentic reviews") ||
            widgetSelectors.some((selector) => document.querySelector(selector));

          const summaryShellDetected =
            loweredPageText.includes("rating snapshot") ||
            loweredPageText.includes("overall rating") ||
            loweredPageText.includes("review this product") ||
            loweredPageText.includes("sort by") ||
            /\b\d+\s*-\s*\d+\s+of\s+\d+\s+reviews\b/i.test(pageText);

          const reviewCardSelectors = [
            "[data-review-id]",
            "[data-bv-review-id]",
            "[class*='bv-content-review' i]",
            "[class*='bv-review' i]",
            "[class*='review-item' i]",
            "[class*='review-card' i]",
            "article[class*='review' i]",
            "li[class*='review' i]"
          ];

          const candidateNodes = [];
          reviewCardSelectors.forEach((selector) => {
            candidateNodes.push(...Array.from(document.querySelectorAll(selector)));
          });

          const reviewSamples = [];
          const seenTexts = new Set();
          let reviewItemCount = 0;

          candidateNodes.forEach((node) => {
            const text = normalizeText(node?.innerText || "");
            const lowered = text.toLowerCase();
            if (!text || text.length < 40) return;
            if (
              lowered.includes("rating snapshot") ||
              lowered.includes("review this product") ||
              lowered.includes("overall rating") ||
              lowered.includes("relevancy info")
            ) {
              return;
            }

            const hasRelativeTime = /\b\d+\s+(?:day|days|hour|hours|week|weeks|month|months|year|years)\s+ago\b/i.test(text);
            const hasTitleNode = !!node.querySelector("h1, h2, h3, h4, [class*='title' i], [itemprop='headline']");
            const hasAuthorNode = !!node.querySelector("[itemprop='author'], [class*='author' i], [class*='nickname' i]");
            const hasBodyLikeText = text.split(" ").length >= 8;

            if (!(hasBodyLikeText && (hasRelativeTime || hasTitleNode || hasAuthorNode))) {
              return;
            }

            const key = lowered.slice(0, 200);
            if (seenTexts.has(key)) return;
            seenTexts.add(key);
            reviewItemCount += 1;
            if (reviewSamples.length < 5) {
              reviewSamples.push(text.slice(0, 180));
            }
          });

          return {
            widgetDetected,
            summaryShellDetected,
            reviewItemCount,
            reviewSamples
          };
        };

          const collectYouTubeLiveSnapshot = () => {
            const threadSelector =
              "ytd-comment-view-model, ytd-comment-renderer";
          const textSelector =
            "#content-text, yt-attributed-string#content-text, #content yt-attributed-string, yt-attributed-string[slot='content'], .yt-core-attributed-string";

          const threadNodes = Array.from(document.querySelectorAll(threadSelector));
          const uniqueTexts = collectUniqueTexts(threadNodes, textSelector, 5);

          return {
            totalMatchedNodes: threadNodes.length,
            uniqueTextCount: uniqueTexts.count,
            sampleTexts: uniqueTexts.samples,
            contentTextNodeCount: document.querySelectorAll(textSelector).length,
            hasContentText: !!document.querySelector(textSelector),
            hasCommentsRoot: !!document.querySelector("#comments"),
            readyState: document.readyState,
            scrollY: window.scrollY || 0,
            viewportHeight: window.innerHeight || 0,
            documentHeight: document.documentElement?.scrollHeight || 0
          };
        };

        const collectYouTubeCommentFragment = () => {
          const commentsRoot = document.querySelector("#comments");
          const threadSelector =
            "ytd-comment-view-model, ytd-comment-renderer";

          const threadNodes = Array.from(document.querySelectorAll(threadSelector));
          const limitedNodes = threadNodes.slice(0, 80);

          const commentsRootHtml = commentsRoot?.outerHTML || "";
          const threadOuterHtml = limitedNodes
            .map((node) => node?.outerHTML || "")
            .filter(Boolean)
            .join("\n");

          return {
            commentsRootHtml,
            commentsRootBytes: commentsRootHtml.length,
            threadOuterHtml,
            threadOuterHtmlBytes: threadOuterHtml.length,
            threadNodeCount: threadNodes.length,
            capturedThreadNodeCount: limitedNodes.length
          };
        };

        const cloneNodeWithShadow = (node, doc) => {
          if (node.nodeType === Node.TEXT_NODE) {
            return doc.createTextNode(node.textContent || "");
          }

          if (node.nodeType !== Node.ELEMENT_NODE) {
            return null;
          }

          const cloned = node.cloneNode(false);

          if (node.shadowRoot) {
            const shadowWrapper = doc.createElement("shadow-root");
            shadowWrapper.setAttribute("data-mode", "open");

            node.shadowRoot.childNodes.forEach((child) => {
              const shadowChild = cloneNodeWithShadow(child, doc);
              if (shadowChild) {
                shadowWrapper.appendChild(shadowChild);
              }
            });

            cloned.appendChild(shadowWrapper);
          }

          node.childNodes.forEach((child) => {
            const clonedChild = cloneNodeWithShadow(child, doc);
            if (clonedChild) {
              cloned.appendChild(clonedChild);
            }
          });

          return cloned;
        };

        const startedAt = Date.now();
        const hostname = location.hostname.toLowerCase();
        const isYouTube = hostname.includes("youtube.com") || hostname.includes("youtu.be");

        const youtubeLiveSnapshot = isYouTube ? collectYouTubeLiveSnapshot() : null;
        const youtubeCommentFragment = isYouTube ? collectYouTubeCommentFragment() : null;
        let reviewWidgetState = !isYouTube ? collectReviewWidgetState() : null;
        let waitedForReviewWidgetMs = 0;

        if (
          !isYouTube &&
          reviewWidgetState?.widgetDetected &&
          reviewWidgetState?.summaryShellDetected &&
          Number(reviewWidgetState?.reviewItemCount || 0) === 0
        ) {
          const maxWaitMs = 4500;
          const intervalMs = 450;
          while (waitedForReviewWidgetMs < maxWaitMs) {
            await sleep(intervalMs);
            waitedForReviewWidgetMs += intervalMs;
            reviewWidgetState = collectReviewWidgetState();
            if (Number(reviewWidgetState?.reviewItemCount || 0) > 0) {
              break;
            }
          }
        }

        const liveOuterHtmlRaw = document.documentElement?.outerHTML || "";
        const liveOuterHtml = withDoctype(liveOuterHtmlRaw);
        const liveOuterMarkers = summarizeHtmlMarkers(liveOuterHtml);

        const doc = document.implementation.createHTMLDocument(document.title || "");
        const clonedRoot = cloneNodeWithShadow(document.documentElement, doc);

        let clonedHtml = "";
        if (!clonedRoot) {
          clonedHtml = liveOuterHtml;
        } else {
          doc.replaceChild(clonedRoot, doc.documentElement);
          clonedHtml = withDoctype(doc.documentElement.outerHTML);
        }

        const clonedMarkers = summarizeHtmlMarkers(clonedHtml);

        let selectedHtml = clonedHtml;
        let selectedStrategy = "cloned_dom";
        let selectionReason = "default_clone_success";
        let mismatchDetected = false;

        if (isYouTube) {
          const liveHasComments =
            Boolean(youtubeLiveSnapshot?.uniqueTextCount > 0) ||
            Boolean(youtubeLiveSnapshot?.totalMatchedNodes > 0) ||
            Boolean(youtubeLiveSnapshot?.hasContentText);

          const cloneHasComments = htmlHasYouTubeComments(clonedMarkers);
          const liveOuterHasComments = htmlHasYouTubeComments(liveOuterMarkers);

          mismatchDetected = liveHasComments && !cloneHasComments;

          if (mismatchDetected) {
            if (liveOuterHasComments) {
              selectedHtml = liveOuterHtml;
              selectedStrategy = "youtube_live_outerhtml_fallback";
              selectionReason =
                "live_dom_has_comments_but_cloned_html_lost_them_using_live_outerhtml";
            } else {
              const fragmentHtml =
                youtubeCommentFragment?.commentsRootHtml ||
                (youtubeCommentFragment?.threadOuterHtml
                  ? `<section id="__ai_captured_youtube_comments">\n${youtubeCommentFragment.threadOuterHtml}\n</section>`
                  : "");

              if (fragmentHtml) {
                selectedHtml = injectBeforeBodyEnd(liveOuterHtml, fragmentHtml);
                selectedStrategy = "youtube_live_outerhtml_plus_comment_fragment_fallback";
                selectionReason =
                  "live_dom_has_comments_cloned_html_lost_them_live_outerhtml_lacks_markers_injected_comment_fragment";
              } else {
                selectedHtml = liveOuterHtml;
                selectedStrategy = "youtube_live_outerhtml_last_resort";
                selectionReason =
                  "live_dom_has_comments_cloned_html_lost_them_no_comment_fragment_available";
              }
            }
          }
        }

        const selectedMarkers = summarizeHtmlMarkers(selectedHtml);

        const diagnostics = {
          url: location.href,
          title: document.title || "",
          hostname,
          isTopWindow: window.top === window,
          readyState: document.readyState,
          scrollY: window.scrollY || 0,
          viewportHeight: window.innerHeight || 0,
          documentHeight: document.documentElement?.scrollHeight || 0,
          cloneDurationMs: Date.now() - startedAt,
          reviewWidgetState,
          waitedForReviewWidgetMs,
          youtubeLiveSnapshot,
          youtubeCommentFragment: isYouTube
            ? {
                commentsRootBytes: youtubeCommentFragment?.commentsRootBytes || 0,
                threadOuterHtmlBytes: youtubeCommentFragment?.threadOuterHtmlBytes || 0,
                threadNodeCount: youtubeCommentFragment?.threadNodeCount || 0,
                capturedThreadNodeCount: youtubeCommentFragment?.capturedThreadNodeCount || 0
              }
            : null,
          liveOuterMarkers,
          clonedMarkers,
          selectedMarkers,
          mismatchDetected,
          selectedStrategy,
          selectionReason
        };

        console.log("[pageBridge][grabPageDOM]", diagnostics);

        return {
          html: selectedHtml,
          diagnostics
        };
      }
    });

    const normalizedResults = (results || [])
      .map((entry) => {
        const rawResult = entry?.result;
        if (!rawResult) return null;

        if (typeof rawResult === "string") {
          return {
            frameId: entry?.frameId ?? null,
            result: {
              html: rawResult,
              diagnostics: {
                legacyReturn: true,
                bytes: rawResult.length
              }
            }
          };
        }

        return {
          frameId: entry?.frameId ?? null,
          result: rawResult
        };
      })
      .filter(Boolean);

    if (!normalizedResults.length) {
      return null;
    }

    const mainEntry =
      normalizedResults.find((entry) => Number(entry.frameId) === 0) ||
      normalizedResults.find((entry) => entry?.result?.diagnostics?.isTopWindow) ||
      normalizedResults[0];

    const frameEntries = normalizedResults.filter((entry) => entry !== mainEntry);

    const mainHtml = String(mainEntry?.result?.html || "");
    const accessibleFrameIds = normalizedResults.map((entry) => entry.frameId);
    const frameSummaries = normalizedResults.map((entry) => ({
      frameId: entry.frameId,
      url: entry?.result?.diagnostics?.url || "",
      hostname: entry?.result?.diagnostics?.hostname || "",
      title: entry?.result?.diagnostics?.title || "",
      bytes: Number(entry?.result?.diagnostics?.selectedMarkers?.bytes || entry?.result?.html?.length || 0),
      isTopWindow: Boolean(entry?.result?.diagnostics?.isTopWindow),
      reviewWidgetState: entry?.result?.diagnostics?.reviewWidgetState || null,
      selectedStrategy: entry?.result?.diagnostics?.selectedStrategy || "unknown"
    }));

    const frameFragments = frameEntries
      .map((entry) => {
        const frameHtml = stripDoctype(entry?.result?.html || "");
        if (!frameHtml) return "";

        const diagnostics = entry?.result?.diagnostics || {};
        const attributes = [
          `data-frame-id="${escapeAttribute(entry.frameId)}"`,
          `data-frame-url="${escapeAttribute(diagnostics.url || "")}"`,
          `data-frame-hostname="${escapeAttribute(diagnostics.hostname || "")}"`,
          `data-frame-title="${escapeAttribute(diagnostics.title || "")}"`,
          `data-selected-strategy="${escapeAttribute(diagnostics.selectedStrategy || "unknown")}"`
        ].join(" ");

        return `<iframe-capture ${attributes}>\n${frameHtml}\n</iframe-capture>`;
      })
      .filter(Boolean)
      .join("\n");

    const mergedHtml = frameFragments
      ? injectBeforeBodyEnd(mainHtml, `\n<section id="__ai_captured_frames">\n${frameFragments}\n</section>`)
      : mainHtml;

    const mergedReviewItemCount = frameSummaries.reduce(
      (sum, frame) => sum + Number(frame?.reviewWidgetState?.reviewItemCount || 0),
      0
    );

    const diagnostics = {
      ...(mainEntry?.result?.diagnostics || {}),
      frameCapture: {
        totalAccessibleFrames: normalizedResults.length,
        mergedFrameCount: frameEntries.length,
        accessibleFrameIds,
        mergedReviewItemCount,
        frameSummaries
      }
    };

    console.log("[pageBridge][grabPageDOM][result]", diagnostics);

    return {
      html: mergedHtml,
      diagnostics
    };
  } catch (e) {
    console.warn("Failed to grab page DOM:", e);
    return null;
  }
};


export async function showPageToast(tabId, message, type = "info") {
  if (!tabId) return;

  let bgColor = "#2563eb";
  if (type === "success") bgColor = "#16a34a";
  if (type === "warning") bgColor = "#d97706";
  if (type === "error") bgColor = "#dc2626";

  try {
    await chrome.scripting.executeScript({
      target: { tabId },
      func: (msg, color) => {
        const oldToast = document.getElementById("__ai_summarizer_toast");
        if (oldToast) oldToast.remove();

        const toast = document.createElement("div");
        toast.id = "__ai_summarizer_toast";
        toast.textContent = msg;

        // Anchor at top-center. Earlier versions sat at top-right (clipped
        // behind the extension popup, which docks there) and bottom-right
        // (too far from where users look — they'd miss it entirely while
        // reading the page). Top-center is the only quadrant that both:
        //   - never overlaps with the extension popup (top-right) or the
        //     scroll-to-top buttons many sites pin to the bottom-right;
        //   - sits in the user's primary visual field, since people read
        //     top-down and a horizontal-centered alert at the top edge is
        //     a near-universal "system message" convention.
        // The `transform: translateX(-50%)` on the X axis combined with
        // `left: 50%` does the centering; the Y-axis transform is the
        // entrance/exit animation.
        Object.assign(toast.style, {
          position: "fixed",
          top: "20px",
          left: "50%",
          zIndex: "2147483647",
          background: color,
          color: "#ffffff",
          padding: "12px 18px",
          borderRadius: "10px",
          boxShadow: "0 6px 18px rgba(0,0,0,0.2)",
          fontSize: "14px",
          fontFamily: "Arial, sans-serif",
          maxWidth: "min(420px, calc(100vw - 40px))",
          lineHeight: "1.4",
          wordBreak: "break-word",
          textAlign: "center",
          opacity: "0",
          transform: "translate(-50%, -8px)",
          transition: "opacity 0.2s ease, transform 0.2s ease"
        });

        document.body.appendChild(toast);

        requestAnimationFrame(() => {
          toast.style.opacity = "1";
          toast.style.transform = "translate(-50%, 0)";
        });

        setTimeout(() => {
          toast.style.opacity = "0";
          toast.style.transform = "translate(-50%, -8px)";
          setTimeout(() => toast.remove(), 220);
        }, 4000);
      },
      args: [message, bgColor]
    });
  } catch (err) {
    console.error("Failed to show page toast:", err);
  }
}

export const inspectLoadedComments = async (tabId) => {
  try {
    const results = await chrome.scripting.executeScript({
      target: { tabId },
      func: () => {
        const hostname = location.hostname.toLowerCase();

        const normalizeText = (text) =>
          String(text || "").replace(/\s+/g, " ").trim();

        const collectUniqueTexts = (nodes, textSelector = null, sampleLimit = 5) => {
          const seen = new Set();
          const samples = [];
          let count = 0;

          nodes.forEach((node) => {
            let text = "";
            if (textSelector) {
              const inner = node.querySelector(textSelector);
              text = normalizeText(inner?.innerText || "");
            } else {
              text = normalizeText(node?.innerText || "");
            }

            const key = text.toLowerCase();
            if (key && key.length >= 8 && !seen.has(key)) {
              seen.add(key);
              count += 1;
              if (samples.length < sampleLimit) {
                samples.push(text.slice(0, 160));
              }
            }
          });

          return {
            count,
            samples
          };
        };

        const genericNoiseMarkers = [
          "translated from",
          "show original",
          "show translation",
          "translate post",
          "promoted",
          "sponsored",
          "privacy policy",
          "terms of service",
          "cookie policy",
          "sign in",
          "sign up",
          "log in",
          "load more comments",
          "show more comments"
        ];

        const normalizeGenericText = (text) =>
          normalizeText(text)
            .replace(/<[^>]+>/g, " ")
            .replace(/\s+/g, " ")
            .trim();

        const isViableGenericText = (text) => {
          const cleaned = normalizeGenericText(text);
          if (!cleaned || cleaned.length < 12) return false;

          const lowered = cleaned.toLowerCase();
          if (genericNoiseMarkers.some((marker) => lowered.includes(marker))) return false;
          if (/^(\d+\s+comments?|\d+\s+replies?)$/i.test(cleaned)) return false;
          if (/<img|src=|data:image|avatar/i.test(cleaned)) return false;
          if (cleaned.length > 1500) return false;
          return true;
        };

        const genericBodySelectors = [
          "[itemprop='reviewBody']",
          "[itemprop='text']",
          "[data-testid*='commentText' i]",
          "[data-testid*='comment-text' i]",
          "[data-testid*='reviewText' i]",
          "[data-testid*='review-text' i]",
          "[data-testid*='body' i]",
          "[data-testid*='content' i]",
          "[class*='comment-text' i]",
          "[class*='comment-body' i]",
          "[class*='comment-content' i]",
          "[class*='review-text' i]",
          "[class*='review-body' i]",
          "[class*='review-content' i]",
          "[class*='reply-text' i]",
          "[class*='reply-body' i]",
          "[class*='content' i]",
          "[class*='body' i]",
          "[class*='text' i]",
          "blockquote",
          "p"
        ];

        const genericRootSelectors = [
          "[role='feed']",
          "[role='list']",
          "[itemtype*='Review' i]",
          "[itemtype*='Comment' i]",
          "[data-testid*='review' i]",
          "[data-testid*='comment' i]",
          "[class*='reviews' i]",
          "[class*='comments' i]",
          "[class*='replies' i]",
          "[class*='discussion' i]",
          "[class*='thread' i]",
          "[id*='reviews' i]",
          "[id*='comments' i]"
        ];

        const getNodeSignature = (node) => {
          const classes = Array.from(node.classList || []).slice(0, 3).join(" ");
          const nodeId = node.id || "";
          return normalizeText(`${node.tagName?.toLowerCase() || ""} ${classes} ${nodeId}`).toLowerCase();
        };

        const pickGenericBody = (node) => {
          const candidates = [];
          const seen = new Set();

          const pushCandidate = (candidate, scoreBase = 0) => {
            const text = normalizeGenericText(candidate?.innerText || candidate?.textContent || "");
            const key = text.toLowerCase();
            if (!isViableGenericText(text)) return;
            if (seen.has(key)) return;
            seen.add(key);

            let score = scoreBase + Math.min(text.length, 420) / 40;
            const signature = getNodeSignature(candidate);
            if (/body|content|text|quote|message|comment|reply|review/i.test(signature)) score += 2;
            if (candidate.tagName === "P" || candidate.tagName === "BLOCKQUOTE") score += 0.8;
            candidates.push({ text, score });
          };

          genericBodySelectors.forEach((selector) => {
            node.querySelectorAll(selector).forEach((candidate) => pushCandidate(candidate, 2));
          });

          node.querySelectorAll(":scope > p, :scope > div, :scope > span, :scope > blockquote").forEach((candidate) => {
            pushCandidate(candidate, 1);
          });

          if (!candidates.length) {
            pushCandidate(node, 0);
          }

          candidates.sort((a, b) => b.score - a.score || b.text.length - a.text.length);
          return candidates[0]?.text || "";
        };

        const findRepeatedChildren = (parent) => {
          const children = Array.from(parent.children || []);
          if (children.length < 2) return [];

          const bySignature = new Map();
          children.forEach((child) => {
            const signature = getNodeSignature(child);
            if (!signature) return;
            if (!bySignature.has(signature)) bySignature.set(signature, []);
            bySignature.get(signature).push(child);
          });

          let best = [];
          let bestScore = 0;

          bySignature.forEach((nodes, signature) => {
            if (nodes.length < 2) return;
            const viable = [];
            let totalLength = 0;

            nodes.forEach((node) => {
              const text = pickGenericBody(node);
              if (!text) return;
              viable.push({ node, text });
              totalLength += text.length;
            });

            if (viable.length < 2) return;

            let score = viable.length * (Math.min(totalLength / viable.length, 220) / 80);
            if (/comment|reply|review|discussion|thread/i.test(signature)) score += 1.5;

            if (score > bestScore) {
              bestScore = score;
              best = viable;
            }
          });

          return best;
        };

        const countGenericStructuredComments = () => {
          const seenRoots = new Set();
          const groups = [];

          const addGroup = (root, label) => {
            if (!root) return;
            const key = root;
            if (seenRoots.has(key)) return;
            seenRoots.add(key);
            const items = findRepeatedChildren(root);
            if (items.length >= 2) {
              groups.push({ root, label, items });
            }
          };

          genericRootSelectors.forEach((selector) => {
            document.querySelectorAll(selector).forEach((root) => addGroup(root, selector));
          });

          document.querySelectorAll("div, section, ul, ol, article").forEach((root) => {
            addGroup(root, "repeated-children");
          });

          groups.sort((a, b) => b.items.length - a.items.length);
          const bestGroup = groups[0];
          if (!bestGroup) {
            return { count: 0, samples: [], groupCount: 0, bestLabel: "" };
          }

          const seenTexts = new Set();
          const samples = [];
          let count = 0;

          bestGroup.items.forEach(({ text }) => {
            const key = text.toLowerCase();
            if (!key || seenTexts.has(key)) return;
            seenTexts.add(key);
            count += 1;
            if (samples.length < 5) {
              samples.push(text.slice(0, 160));
            }
          });

          return {
            count,
            samples,
            groupCount: groups.length,
            bestLabel: bestGroup.label
          };
        };

        const countAmazonReviews = () => {
          const normalizeAmazonText = (text) =>
            normalizeText(text)
              .replace(/<[^>]+>/g, " ")
              .replace(/\s+/g, " ")
              .trim();

          const extractVisibleTextFromNode = (node) => {
            if (!node) return "";
            const clone = node.cloneNode(true);
            clone
              .querySelectorAll(
                "img, picture, video, source, svg, style, script, button, input, textarea, select, [aria-hidden='true']"
              )
              .forEach((el) => el.remove());
            return normalizeAmazonText(clone.innerText || clone.textContent || "");
          };

          const isViableAmazonReviewText = (text, { title = "", author = "" } = {}) => {
            const cleaned = normalizeAmazonText(text);
            if (!cleaned || cleaned.length < 20) return false;

            const lowered = cleaned.toLowerCase();
            if (lowered === title.toLowerCase()) return false;
            if (lowered === author.toLowerCase()) return false;
            if (lowered.startsWith("reviewed in ")) return false;
            if (lowered.includes("out of 5 stars")) return false;
            if (lowered.includes("found this helpful")) return false;
            if (lowered.startsWith("translate")) return false;
            if (lowered === "helpful" || lowered === "report") return false;
            if (lowered.includes("see more reviews") || lowered.includes("see all reviews")) return false;
            if (/<img|src=|m\.media-amazon\.com\/images|amazon-avatars-global/i.test(cleaned)) return false;
            return true;
          };

          const pickAmazonReviewBody = (node, titleText, authorText) => {
            const bodySelectors = [
              "[data-hook='review-collapsed'] .review-text-content span",
              "[data-hook='review-collapsed'] .review-text-content",
              "[data-hook='review-collapsed'] [data-hook='review-body'] span",
              "[data-hook='review-collapsed'] [data-hook='review-body']",
              "div[data-hook='review-body'] span",
              "div[data-hook='review-body']",
              "span[data-hook='review-body'] span",
              "span[data-hook='review-body']",
              "div[data-hook='review-collapsed'] span",
              "div[data-hook='review-collapsed']",
              "[data-hook='review-collapsed'] span",
              "[data-hook='review-collapsed']",
              ".review-text span",
              ".review-text",
              ".review-text-content span",
              ".review-text-content",
              ".cr-original-review-text",
              ".review-data"
            ];

            const candidates = [];
            const seen = new Set();

            bodySelectors.forEach((selector) => {
              node.querySelectorAll(selector).forEach((candidate) => {
                const text = extractVisibleTextFromNode(candidate);
                const lowered = text.toLowerCase();
                if (!isViableAmazonReviewText(text, { title: titleText, author: authorText })) return;
                if (seen.has(lowered)) return;
                seen.add(lowered);
                candidates.push(text);
              });
            });

            if (!candidates.length) {
              node.querySelectorAll("span, div, p").forEach((candidate) => {
                const text = extractVisibleTextFromNode(candidate);
                const lowered = text.toLowerCase();
                if (!isViableAmazonReviewText(text, { title: titleText, author: authorText })) return;
                if (seen.has(lowered)) return;
                seen.add(lowered);
                candidates.push(text);
              });
            }

            candidates.sort((a, b) => b.length - a.length);
            return candidates[0] || "";
          };

          const seen = new Set();
          const samples = [];
          let count = 0;

          const containers = Array.from(
            document.querySelectorAll(
              [
                "div[data-hook='review']",
                "li[data-hook='review']",
                "article[data-hook='review']",
                "section[data-hook='review']",
                "div.review",
                "div[id^='customer_review-']",
                "li[id^='customer_review-']",
                "div[id*='customer_review-']",
                "[data-review-id]",
                "[cel_widget_id^='customer_review-']",
                "div.a-section.review",
                "li.a-section.review",
                "div.a-section.celwidget[id^='customer_review-']",
                "div.a-section.celwidget[data-review-id]"
              ].join(", ")
            )
          );

          containers.forEach((node) => {
            const reviewId = (
              node.getAttribute("data-review-id") ||
              node.getAttribute("cel_widget_id") ||
              node.id ||
              ""
            ).trim();

            const titleText = normalizeAmazonText(
              node.querySelector(
                "a[data-hook='review-title'] span, span[data-hook='review-title'], .review-title-content span, a.review-title span, a.review-title"
              )?.innerText || ""
            );
            const authorText = normalizeAmazonText(
              node.querySelector("span.a-profile-name, .a-profile-content")?.innerText || ""
            );
            const bodyText = pickAmazonReviewBody(node, titleText, authorText);
            const text = normalizeAmazonText(
              titleText && bodyText && !bodyText.toLowerCase().includes(titleText.toLowerCase())
                ? `${titleText}. ${bodyText}`
                : bodyText || titleText
            );
            const lowered = text.toLowerCase();

            if (!text || text.length < 8) return;
            if (!isViableAmazonReviewText(text, { title: titleText, author: authorText })) {
              return;
            }

            const key = reviewId || lowered;
            if (seen.has(key)) return;
            seen.add(key);
            count += 1;
            if (samples.length < 5) {
              samples.push(text.slice(0, 160));
            }
          });

          return { count, samples };
        };

        const countBookingReviews = () => {
          const normalizeBookingText = (text) =>
            normalizeText(text)
              .replace(/<[^>]+>/g, " ")
              .replace(/\s+/g, " ")
              .trim();

          const isViableBookingReviewText = (text) => {
            const cleaned = normalizeBookingText(text);
            if (!cleaned || cleaned.length < 20) return false;

            const lowered = cleaned.toLowerCase();
            if (lowered.startsWith("read more")) return false;
            if (lowered.startsWith("show more")) return false;
            if (lowered.startsWith("translate")) return false;
            if (lowered.includes("translated by")) return false;
            if (lowered.includes("see availability")) return false;
            if (lowered.includes("location score")) return false;
            if (lowered.includes("staff")) return false;
            if (lowered.includes("cleanliness")) return false;
            if (lowered.includes("comfort")) return false;
            if (lowered.includes("value for money")) return false;
            if (/^\d+(\.\d+)?\/10$/.test(lowered)) return false;
            return true;
          };

          const reviewSelectors = [
            "div[data-testid='review-card']",
            "li[data-testid='review-card']",
            "div[data-testid='review-item']",
            "article[data-testid='review-card']",
            "[data-testid='review-card']",
            "[data-review-id]"
          ];

          const bodySelectors = [
            "[data-testid='review-text']",
            "[data-testid='review-comment']",
            "[data-testid='review-pos-overview']",
            "[data-testid='review-neg-overview']",
            "[data-testid='review-positive-text']",
            "[data-testid='review-negative-text']",
            "[data-testid='review-title']",
            "[lang]"
          ];

          const containers = Array.from(document.querySelectorAll(reviewSelectors.join(", ")));
          const seen = new Set();
          const samples = [];
          let count = 0;

          const pickReviewText = (node) => {
            const candidates = [];

            bodySelectors.forEach((selector) => {
              node.querySelectorAll(selector).forEach((candidate) => {
                const text = normalizeBookingText(candidate?.innerText || candidate?.textContent || "");
                if (isViableBookingReviewText(text)) {
                  candidates.push(text);
                }
              });
            });

            if (!candidates.length) {
              const fallbackText = normalizeBookingText(node?.innerText || node?.textContent || "");
              if (isViableBookingReviewText(fallbackText)) {
                candidates.push(fallbackText);
              }
            }

            candidates.sort((a, b) => b.length - a.length);
            return candidates[0] || "";
          };

          containers.forEach((node) => {
            const text = pickReviewText(node);
            const key = text.toLowerCase();
            if (!key || seen.has(key)) return;
            seen.add(key);
            count += 1;
            if (samples.length < 5) {
              samples.push(text.slice(0, 160));
            }
          });

          return {
            count,
            samples,
            containerCount: containers.length
          };
        };

        const countXReplies = () => {
          const seen = new Set();
          const samples = [];
          let count = 0;

          const containers = Array.from(
            document.querySelectorAll("article[data-testid='tweet'], div[data-testid='cellInnerDiv'] article[role='article']")
          );

          const mainStatusMatch = location.pathname.match(/\/status\/(\d+)/i);
          const mainStatusId = mainStatusMatch ? mainStatusMatch[1] : null;
          let skippedMainTweet = false;

          containers.forEach((node) => {
            const textNode = node.querySelector("[data-testid='tweetText']");
            const text = normalizeText(textNode?.innerText || "");
            const statusLink = node.querySelector("a[href*='/status/']");
            const statusMatch = (statusLink?.getAttribute("href") || "").match(/\/status\/(\d+)/i);
            const statusId = statusMatch ? statusMatch[1] : "";

            if (mainStatusId && statusId === mainStatusId && !skippedMainTweet) {
              skippedMainTweet = true;
              return;
            }

            if (!text || text.length < 8) return;

            const lowered = text.toLowerCase();
            if (
              lowered.startsWith("show more") ||
              lowered.startsWith("translate post") ||
              lowered.startsWith("view analytics")
            ) {
              return;
            }

            const key = statusId || lowered;
            if (seen.has(key)) return;
            seen.add(key);
            count += 1;
            if (samples.length < 5) {
              samples.push(text.slice(0, 160));
            }
          });

          return { count, samples, containerCount: containers.length };
        };

        let platform = "generic";
        let estimatedCount = 0;
        let recommendedAction = "ready";
        let message = "";
        let selectorsChecked = [];
        let debug = {
          url: location.href,
          hostname,
          readyState: document.readyState,
          scrollY: window.scrollY || 0,
          viewportHeight: window.innerHeight || 0,
          documentHeight: document.documentElement?.scrollHeight || 0
        };

        if (hostname.includes("youtube.com") || hostname.includes("youtu.be")) {
          platform = "youtube";
          const threadSelector =
            "ytd-comment-view-model, ytd-comment-renderer";
          const textSelector =
            "#content-text, yt-attributed-string#content-text, #content yt-attributed-string, yt-attributed-string[slot='content'], .yt-core-attributed-string";

          const threads = Array.from(document.querySelectorAll(threadSelector));
          const uniqueTexts = collectUniqueTexts(threads, textSelector, 5);
          estimatedCount = uniqueTexts.count;

          selectorsChecked = [
            "ytd-comment-thread-renderer",
            "ytd-comment-view-model",
            "ytd-comment-renderer"
          ];

          debug = {
            ...debug,
            totalMatchedNodes: threads.length,
            contentTextNodeCount: document.querySelectorAll(textSelector).length,
            hasContentText: !!document.querySelector(textSelector),
            sampleTexts: uniqueTexts.samples,
            liveMarkers: {
              hasYtdThread: !!document.querySelector("ytd-comment-thread-renderer"),
              hasYtdViewModel: !!document.querySelector("ytd-comment-view-model"),
              hasYtdCommentRenderer: !!document.querySelector("ytd-comment-renderer"),
              hasCommentSection: !!document.querySelector("#comments")
            }
          };

          if (estimatedCount === 0) {
            recommendedAction = "comments_not_ready";
            message =
              "No visible comments are loaded yet. Scroll down to the comments section, then run Basic Analysis again, or use Deep Comment Analysis.";
          } else if (estimatedCount < 20) {
            recommendedAction = "scroll_more";
            message =
              `Only ${estimatedCount} comments are currently loaded. Scroll further down for a stronger Basic Analysis, or use Deep Comment Analysis.`;
          } else if (estimatedCount < 50) {
            recommendedAction = "scroll_more";
            message =
              `${estimatedCount} comments are currently loaded. You can scroll further for a richer Basic Analysis, or continue now.`;
          } else {
            recommendedAction = "ready";
            message = `About ${estimatedCount} comments are currently loaded. Basic Analysis is ready.`;
          }
        } else if (hostname.includes("reddit.com")) {
          platform = "reddit";
          const threads = Array.from(document.querySelectorAll("shreddit-comment, div[data-testid='comment']"));
          const uniqueTexts = collectUniqueTexts(threads, "[slot='comment'], .md", 5);
          estimatedCount = uniqueTexts.count;
          selectorsChecked = ["shreddit-comment", "div[data-testid='comment']"];
          debug = {
            ...debug,
            totalMatchedNodes: threads.length,
            sampleTexts: uniqueTexts.samples
          };

          if (estimatedCount === 0) {
            recommendedAction = "comments_not_ready";
            message =
              "No visible Reddit comments are loaded yet. Expand the thread or scroll further before Basic Analysis.";
          } else if (estimatedCount < 20) {
            recommendedAction = "scroll_more";
            message =
              `Only ${estimatedCount} Reddit comments are currently visible. Scroll further or expand more replies for better coverage.`;
          } else if (estimatedCount < 50) {
            recommendedAction = "limited_but_usable";
            message =
              `${estimatedCount} Reddit comments are currently visible. Basic Analysis can run now, but more replies may improve coverage.`;
          } else {
            recommendedAction = "ready";
            message = `About ${estimatedCount} Reddit comments are currently visible. Basic Analysis is ready.`;
          }
        } else if (hostname.includes("bilibili.com") || hostname.includes("b23.tv")) {
          platform = "bilibili";
          const threads = Array.from(
            document.querySelectorAll(
              "bili-comment-renderer, bili-comment-thread-renderer, .reply-item, .sub-reply-item, .list-item.reply-wrap, .comment-item, .comment-list .item, .bili-comment-thread-renderer, .bili-comment-renderer, [class*='reply-item'], [class*='comment-item']"
            )
          );
          const uniqueTexts = collectUniqueTexts(
            threads,
            "#content, #content .text, #content .desc, .reply-content, .reply-content-container, [class*='reply-content'], [class*='comment-content'], .content, .text, .desc",
            5
          );
          estimatedCount = uniqueTexts.count;
          selectorsChecked = [
            ".reply-item",
            ".sub-reply-item",
            ".list-item.reply-wrap",
            ".comment-item",
            ".comment-list .item",
            ".bili-comment-thread-renderer",
            ".bili-comment-renderer"
          ];
          debug = {
            ...debug,
            totalMatchedNodes: threads.length,
            sampleTexts: uniqueTexts.samples
          };

          if (estimatedCount === 0) {
            recommendedAction = "comments_not_ready";
            message =
              "No visible Bilibili comments are loaded yet. Scroll to the comment section and expand replies before Basic Analysis.";
          } else if (estimatedCount < 20) {
            recommendedAction = "scroll_more";
            message =
              `Only ${estimatedCount} Bilibili comments are currently visible. Scroll further or expand replies for better coverage.`;
          } else if (estimatedCount < 50) {
            recommendedAction = "limited_but_usable";
            message =
              `${estimatedCount} Bilibili comments are currently visible. Basic Analysis can run now, but more scrolling may improve coverage.`;
          } else {
            recommendedAction = "ready";
            message = `About ${estimatedCount} Bilibili comments are currently visible. Basic Analysis is ready.`;
          }
        } else if (hostname.includes("google.") && location.pathname.toLowerCase().startsWith("/maps")) {
          platform = "google_reviews";
          const threads = Array.from(document.querySelectorAll("div[data-review-id], div.jftiEf"));
          const uniqueTexts = collectUniqueTexts(threads, ".wiI7pd, .MyEned", 5);
          estimatedCount = uniqueTexts.count;
          selectorsChecked = ["div[data-review-id]", "div.jftiEf"];
          debug = {
            ...debug,
            totalMatchedNodes: threads.length,
            sampleTexts: uniqueTexts.samples
          };

          if (estimatedCount === 0) {
            recommendedAction = "comments_not_ready";
            message =
              "No visible Google reviews are loaded yet. Open the reviews panel and scroll further before Basic Analysis.";
          } else if (estimatedCount < 10) {
            recommendedAction = "scroll_more";
            message =
              `Only ${estimatedCount} Google reviews are currently visible. Scroll the reviews panel for better coverage.`;
          } else if (estimatedCount < 50) {
            recommendedAction = "limited_but_usable";
            message =
              `${estimatedCount} Google reviews are currently visible. Basic Analysis can run now, but more scrolling may improve coverage.`;
          } else {
            recommendedAction = "ready";
            message = `About ${estimatedCount} Google reviews are currently visible. Basic Analysis is ready.`;
          }
        } else if (hostname === "x.com" || hostname.endsWith(".x.com") || hostname.includes("twitter.com")) {
          platform = "x";
          const xReplies = countXReplies();
          estimatedCount = xReplies.count;
          selectorsChecked = [
            "article[data-testid='tweet']",
            "[data-testid='tweetText']",
            "[data-testid='User-Name']",
            "time"
          ];
          debug = {
            ...debug,
            totalMatchedNodes: xReplies.containerCount,
            sampleTexts: xReplies.samples
          };

          if (estimatedCount === 0) {
            recommendedAction = "comments_not_ready";
            message =
              "No visible X replies are currently loaded. Open a post thread and scroll through replies before Basic Analysis.";
          } else if (estimatedCount < 10) {
            recommendedAction = "scroll_more";
            message =
              `Only ${estimatedCount} X replies are currently visible. Scroll further down the thread for better coverage.`;
          } else if (estimatedCount < 50) {
            recommendedAction = "limited_but_usable";
            message =
              `${estimatedCount} X replies are currently visible. Basic Analysis can run now, but more scrolling may improve coverage.`;
          } else {
            recommendedAction = "ready";
            message = `About ${estimatedCount} X replies are currently visible. Basic Analysis is ready.`;
          }
        } else if (hostname.includes("amazon.")) {
          platform = "amazon_reviews";
          const amazon = countAmazonReviews();
          estimatedCount = amazon.count;
          selectorsChecked = [
            "div[data-hook='review']",
            "li[data-hook='review']",
            "[data-review-id]",
            "[cel_widget_id^='customer_review-']",
            "div[data-hook='review-body']",
            "[data-hook='review-collapsed']",
            ".review-text-content"
          ];
          debug = {
            ...debug,
            sampleTexts: amazon.samples
          };

          if (estimatedCount === 0) {
            recommendedAction = "comments_not_ready";
            message =
              "No visible Amazon reviews are loaded yet. Scroll to the review section and wait for reviews to render before Basic Analysis.";
          } else if (estimatedCount < 10) {
            recommendedAction = "scroll_more";
            message =
              `Only ${estimatedCount} Amazon reviews are currently visible. Scroll further for better coverage.`;
          } else if (estimatedCount < 50) {
            recommendedAction = "limited_but_usable";
            message =
              `${estimatedCount} Amazon reviews are currently visible. Basic Analysis can run now, but more scrolling may improve coverage.`;
          } else {
            recommendedAction = "ready";
            message = `About ${estimatedCount} Amazon reviews are currently visible. Basic Analysis is ready.`;
          }
        } else if (hostname.includes("booking.com")) {
          platform = "booking_reviews";
          const booking = countBookingReviews();
          estimatedCount = booking.count;
          selectorsChecked = [
            "div[data-testid='review-card']",
            "li[data-testid='review-card']",
            "div[data-testid='review-item']",
            "[data-review-id]",
            "[data-testid='review-text']",
            "[data-testid='review-comment']"
          ];
          debug = {
            ...debug,
            totalMatchedNodes: booking.containerCount,
            sampleTexts: booking.samples
          };

          if (estimatedCount === 0) {
            recommendedAction = "comments_not_ready";
            message =
              "No visible Booking reviews are loaded yet. Open the reviews section and scroll further before Basic Analysis.";
          } else if (estimatedCount < 10) {
            recommendedAction = "scroll_more";
            message =
              `Only ${estimatedCount} Booking reviews are currently visible. Scroll further for better coverage.`;
          } else if (estimatedCount < 50) {
            recommendedAction = "limited_but_usable";
            message =
              `${estimatedCount} Booking reviews are currently visible. Basic Analysis can run now, but more scrolling may improve coverage.`;
          } else {
            recommendedAction = "ready";
            message = `About ${estimatedCount} Booking reviews are currently visible. Basic Analysis is ready.`;
          }
        } else {
          platform = "generic";
          const selectorGroups = [
            "[data-testid*='comment' i]",
            "[class*='comment' i]",
            "[id*='comment' i]",
            "article[class*='comment' i]",
            "li[class*='comment' i]",
            "[itemtype*='Comment' i]"
          ];
          selectorsChecked = selectorGroups;

          let allNodes = [];
          selectorGroups.forEach((selector) => {
            allNodes.push(...Array.from(document.querySelectorAll(selector)));
          });

          const uniqueTexts = collectUniqueTexts(allNodes, null, 5);
          const structuredGeneric = countGenericStructuredComments();
          const reviewWidgetState = collectReviewWidgetState();
          estimatedCount = Math.max(
            uniqueTexts.count,
            structuredGeneric.count,
            Number(reviewWidgetState.reviewItemCount || 0)
          );

          const loadMoreExists =
            !!document.querySelector("button, a, [role='button']") &&
            Array.from(document.querySelectorAll("button, a, [role='button']")).some((el) => {
              const text = (el.innerText || "").toLowerCase().trim();
              return (
                text.includes("load more") ||
                text.includes("show more") ||
                text.includes("next") ||
                text.includes("more comments") ||
                text.includes("view more")
              );
            });

          debug = {
            ...debug,
            totalMatchedNodes: allNodes.length,
            selectorSampleTexts: uniqueTexts.samples,
            structuredSampleTexts: structuredGeneric.samples,
            sampleTexts: structuredGeneric.samples.length > 0 ? structuredGeneric.samples : uniqueTexts.samples,
            structuredGroupCount: structuredGeneric.groupCount,
            bestStructuredGroup: structuredGeneric.bestLabel,
            loadMoreExists,
            reviewWidgetDetected: reviewWidgetState.widgetDetected,
            reviewWidgetState
          };

          if (estimatedCount === 0 && reviewWidgetState.widgetDetected) {
            recommendedAction = "comments_not_ready";
            message =
              "A review widget is present on this page, but the review cards do not appear to be fully loaded yet. Scroll a bit further or wait for reviews to render before running Basic Analysis.";
          } else if (estimatedCount === 0) {
            recommendedAction = "comments_not_ready";
            message =
              "No obvious comments are currently loaded on this page. Try scrolling further, expanding comments, or use Deep Comment Analysis.";
          } else if (estimatedCount < 10 && loadMoreExists) {
            recommendedAction = "try_load_more";
            message =
              `Only ${estimatedCount} comments are currently visible. Try clicking "Load more" or scrolling further before running Basic Analysis.`;
          } else if (estimatedCount < 20) {
            recommendedAction = "scroll_more";
            message =
              `Only ${estimatedCount} comments are currently visible. Scroll further or use Deep Comment Analysis for better coverage.`;
          } else if (estimatedCount < 50) {
            recommendedAction = "limited_but_usable";
            message =
              `${estimatedCount} comments are currently visible. Basic Analysis can run now, but Deep Analysis may capture more.`;
          } else {
            recommendedAction = "ready";
            message = `About ${estimatedCount} comments are currently visible. Basic Analysis is ready.`;
          }
        }

        return {
          platform,
          estimatedCount,
          recommendedAction,
          message,
          selectorsChecked,
          debug
        };
      }
    });

    const normalizedResults = (results || [])
      .map((entry) => ({
        frameId: entry?.frameId ?? null,
        result: entry?.result || null
      }))
      .filter((entry) => entry.result);

    const fallbackResult = {
      platform: "generic",
      estimatedCount: 0,
      recommendedAction: "unknown",
      message: "The page pre-check could not confidently estimate how many comments are loaded on this page.",
      selectorsChecked: [
        "[data-testid*='comment' i]",
        "[class*='comment' i]",
        "[data-testid*='review' i]",
        "[class*='review' i]",
        "[id*='comment' i]",
        "[id*='review' i]"
      ],
      debug: {
        unreliableEstimate: true,
        inspectionRan: true,
        frameCount: normalizedResults.length
      }
    };

    const scoreInspectionResult = (entry) => {
      const result = entry?.result || {};
      const platform = String(result.platform || "").toLowerCase();
      const estimatedCount = Number(result.estimatedCount || 0);
      const selectorsChecked = Array.isArray(result.selectorsChecked) ? result.selectorsChecked.length : 0;
      const structuredGroupCount = Number(result?.debug?.structuredGroupCount || 0);
      const totalMatchedNodes = Number(result?.debug?.totalMatchedNodes || 0);
      const reviewWidgetDetected = Boolean(result?.debug?.reviewWidgetDetected);
      const isTopFrame = Number(entry?.frameId) === 0;

      let score = estimatedCount * 1000;
      if (platform && platform !== "unknown") score += 200;
      score += selectorsChecked * 5;
      score += structuredGroupCount * 20;
      score += Math.min(50, totalMatchedNodes);
      if (reviewWidgetDetected) score += 80;
      if (isTopFrame) score += 10;
      return score;
    };

    const bestEntry = normalizedResults.length
      ? normalizedResults.slice().sort((a, b) => scoreInspectionResult(b) - scoreInspectionResult(a))[0]
      : null;

    const bestResult = bestEntry?.result || null;
    const selectorsChecked = Array.isArray(bestResult?.selectorsChecked) ? bestResult.selectorsChecked : [];
    const finalResult = bestResult
      ? {
          ...bestResult,
          platform: bestResult.platform || "generic",
          debug: {
            ...(bestResult.debug || {}),
            frameCount: normalizedResults.length,
            selectedFrameId: bestEntry?.frameId ?? null,
            unreliableEstimate:
              String(bestResult.platform || "").toLowerCase() === "unknown" ||
              selectorsChecked.length === 0
          },
          selectorsChecked:
            selectorsChecked.length > 0
              ? selectorsChecked
              : fallbackResult.selectorsChecked
        }
      : fallbackResult;

    if (String(finalResult.platform || "").toLowerCase() === "unknown") {
      finalResult.platform = "generic";
      finalResult.message = finalResult.message || fallbackResult.message;
    }

    console.log("[pageBridge][inspectLoadedComments]", finalResult);
    return finalResult;
  } catch (error) {
    console.warn("Failed to inspect current page comments:", error);
    return {
      platform: "generic",
      estimatedCount: 0,
      recommendedAction: "unknown",
      message: "The page pre-check could not confidently estimate how many comments are loaded on this page.",
      selectorsChecked: [
        "[data-testid*='comment' i]",
        "[class*='comment' i]",
        "[data-testid*='review' i]",
        "[class*='review' i]",
        "[id*='comment' i]",
        "[id*='review' i]"
      ],
      debug: {
        unreliableEstimate: true,
        inspectionRan: false,
        error: error?.message || String(error)
      }
    };
  }
};

export const ensureKeepAlivePort = async (tabId, keepAlivePorts) => {
  if (!tabId) return false;

  try {
    await chrome.scripting.executeScript({
      target: { tabId },
      func: () => {
        const globalKey = "__aiSummarizerKeepAlive";
        const existing = window[globalKey];

        if (existing?.port) {
          return;
        }

        const port = chrome.runtime.connect({ name: "analysis-keepalive" });
        const intervalId = window.setInterval(() => {
          try {
            port.postMessage({ type: "ping", ts: Date.now() });
          } catch {
            // Port may already be closed.
          }
        }, 20000);

        port.onDisconnect.addListener(() => {
          window.clearInterval(intervalId);
          delete window[globalKey];
        });

        window[globalKey] = { port, intervalId };
        port.postMessage({ type: "ping", ts: Date.now(), initial: true });
      }
    });

    return true;
  } catch (error) {
    console.warn("[background] Failed to establish keep-alive port.", {
      tabId,
      message: error?.message || String(error)
    });
    return false;
  }
};

export const releaseKeepAlivePort = (tabId, keepAlivePorts) => {
  if (!tabId) return;

  const port = keepAlivePorts.get(tabId);
  keepAlivePorts.delete(tabId);

  if (!port) return;

  try {
    port.disconnect();
  } catch (error) {
    console.warn("[background] Failed to disconnect keep-alive port.", {
      tabId,
      message: error?.message || String(error)
    });
  }
};
