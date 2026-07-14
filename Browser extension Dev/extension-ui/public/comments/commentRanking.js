// commentRanking.js

// Sites with time-streamed discussions where burst ranking (density + decay)
// adds signal. Comments tend to have reliable timestamps and value decays
// with age (or spikes during hot moments).
const DISCUSSION_HOST_PATTERNS = [
  // Video platforms
  "youtube.com",
  "bilibili.com",
  "tiktok.com",
  "vimeo.com",
  // News (comment sections)
  "cnn.com",
  "bbc.com",
  "nytimes.com",
  "theguardian.com",
  "abc.net.au",
  // Discussion forums / social
  "reddit.com",
  "twitter.com",
  "x.com",
  "news.ycombinator.com",
  "lobste.rs",
  "mastodon.social"
];

// Sites whose comments are evergreen reviews — burst ranking does NOT apply
// (a 3-year-old 1-star review carries the same weight as yesterday's 5-star).
// Matched against host + path so we can pin reviews to specific URL shapes
// (e.g. Google Reviews lives under google.com/maps/).
const REVIEWS_URL_PATTERNS = [
  // Amazon (any TLD)
  { host: "amazon." },
  // Booking
  { host: "booking.com" },
  // Google Reviews (under Maps)
  { host: "google.", path: "/maps" },
  // Major retailers
  { host: "bestbuy.com" },
  { host: "jbhifi.com.au" },
  // Review aggregators
  { host: "yelp.com" },
  { host: "tripadvisor." },
  { host: "trustpilot.com" }
];

const BURST_DISCUSSION_MIN_COMMENTS = 30;

function detectSiteType(pageUrl = "") {
  try {
    const url = new URL(pageUrl);
    const host = url.hostname.toLowerCase();
    const path = url.pathname.toLowerCase();

    for (const rule of REVIEWS_URL_PATTERNS) {
      if (!host.includes(rule.host)) continue;
      if (rule.path && !path.includes(rule.path)) continue;
      return "reviews";
    }

    if (DISCUSSION_HOST_PATTERNS.some((pattern) => host.includes(pattern))) {
      return "discussion";
    }

    return "generic";
  } catch {
    return "generic";
  }
}

// Temporal-confidence assessment for the unified scoring formula.
//
//   alpha_cov    = (#timestamps that parse) / N, gated to 0 when below 0.6
//                  so a sparse-time page never hijacks the time factors.
//   alpha_spread = clamp(IQR_days / 7, 0, 1) — when comments cluster in a
//                  window narrower than a week, density / decay can no longer
//                  differentiate between them, so we attenuate the time term.
//   alpha_size   = sigmoid((N - 30) / 8) — soft replacement for the legacy
//                  N >= 30 hard threshold.
//
// alpha = alpha_cov_gated * alpha_spread * alpha_size, in [0, 1].
//
// Used by `shouldUseBurstRanking` for the `generic` site type to enable
// burst-style scoring on unknown sites whose timestamps actually look usable
// (filling the §12 limitation in RANKING_ALGORITHM_SIMPLE.md).
function assessTemporalConfidence(comments = []) {
  const n = comments.length;
  if (n === 0) {
    return {
      alpha: 0,
      alphaCov: 0,
      alphaSpread: 0,
      alphaSize: 0,
      iqrDays: 0,
      parsedCount: 0,
      n: 0
    };
  }

  const epochs = [];
  for (const c of comments) {
    const ts = typeof c === "string" ? null : c?.timestamp;
    const ms = toSafeTimestampMs(ts);
    if (ms != null) epochs.push(ms);
  }

  const parsedCount = epochs.length;
  const alphaCov = parsedCount / n;
  const alphaCovGated = alphaCov >= 0.6 ? alphaCov : 0;

  let iqrDays = 0;
  if (epochs.length >= 4) {
    const sorted = [...epochs].sort((a, b) => a - b);
    const q1Idx = Math.floor(sorted.length * 0.25);
    const q3Idx = Math.floor(sorted.length * 0.75);
    const q1 = sorted[q1Idx];
    const q3 = sorted[q3Idx];
    iqrDays = Math.max(0, (q3 - q1) / (1000 * 60 * 60 * 24));
  }
  const alphaSpread = Math.min(1, iqrDays / 7);

  const alphaSize = 1 / (1 + Math.exp(-(n - 30) / 8));

  const alpha = alphaCovGated * alphaSpread * alphaSize;

  return {
    alpha,
    alphaCov,
    alphaSpread,
    alphaSize,
    iqrDays,
    parsedCount,
    n
  };
}

function shouldUseBurstRanking(comments = [], pageUrl = "") {
  const siteType = detectSiteType(pageUrl);
  const count = comments.length;
  const tc = assessTemporalConfidence(comments);

  if (siteType === "reviews") {
    // Evergreen reviews: time factors are explicitly disabled regardless of
    // how rich the timestamps look. A 3-year-old 1-star review still matters.
    return {
      enabled: false,
      siteType,
      commentCount: count,
      alpha: 0,
      temporalConfidence: tc,
      reason: "evergreen_reviews"
    };
  }

  if (siteType === "discussion") {
    // Whitelisted discussion sites preserve the legacy binary heuristic so we
    // don't perturb known-good behavior (e.g. tightly-clustered Bilibili
    // threads stay on burst even though tc.alpha would attenuate them — the
    // change is numerically negligible there but we keep behavior identical
    // for safety).
    const enabled = count >= BURST_DISCUSSION_MIN_COMMENTS;
    return {
      enabled,
      siteType,
      commentCount: count,
      alpha: enabled ? 1.0 : 0.0,
      temporalConfidence: tc,
      reason: enabled ? "burst_enabled" : "insufficient_comments_for_discussion"
    };
  }

  // siteType === "generic": data-driven. Enable burst-style scoring when the
  // observed timestamps are dense, well-spread, and the sample is large.
  // Replaces the previous "unknown_site_type -> always off" default that
  // RANKING_ALGORITHM_SIMPLE.md §12 flagged as a limitation.
  const enabled = tc.alpha >= 0.5;
  return {
    enabled,
    siteType,
    commentCount: count,
    alpha: tc.alpha,
    temporalConfidence: tc,
    reason: enabled
      ? `generic_temporal_confidence=${tc.alpha.toFixed(2)}`
      : `generic_low_temporal_confidence=${tc.alpha.toFixed(2)}`
  };
}

function toSafeNumber(value, fallback = 0) {
  if (value === null || value === undefined || value === "") {
    return fallback;
  }

  if (typeof value === "number") {
    return Number.isFinite(value) ? value : fallback;
  }

  const text = String(value).trim().replace(/,/g, "");
  if (!text) return fallback;

  const compactMatch = text.match(/^(\d+(?:\.\d+)?)([kmb])$/i);
  if (compactMatch) {
    const num = Number(compactMatch[1]);
    const suffix = compactMatch[2].toLowerCase();

    if (!Number.isFinite(num)) return fallback;

    if (suffix === "k") return Math.round(num * 1000);
    if (suffix === "m") return Math.round(num * 1000000);
    if (suffix === "b") return Math.round(num * 1000000000);
  }

  const num = Number(text);
  return Number.isFinite(num) ? num : fallback;
}

// Defense-in-depth: parses relative-time strings the backend may have failed
// to normalize (e.g. when a future scraper path forgets to call
// normalize_timestamp). Mirrors the regex contract in
// Backend/Scraper/utils/scraper_utils.py:_normalize_relative_timestamp.
const _RELATIVE_TIME_UNIT_MS = {
  second: 1000,
  minute: 60 * 1000,
  hour: 60 * 60 * 1000,
  day: 24 * 60 * 60 * 1000,
  week: 7 * 24 * 60 * 60 * 1000,
  month: 30 * 24 * 60 * 60 * 1000,
  year: 365 * 24 * 60 * 60 * 1000
};

const _COMPACT_UNIT_MAP = {
  s: "second",
  sec: "second",
  m: "minute",
  min: "minute",
  h: "hour",
  d: "day",
  w: "week",
  mo: "month",
  mon: "month",
  y: "year",
  yr: "year"
};

function _parseRelativeTimestampMs(raw) {
  if (!raw) return null;

  let lowered = String(raw).replace(/\s+/g, " ").trim().toLowerCase();
  if (!lowered) return null;

  // Strip the same decorations the backend strips, so e.g.
  // "6 years ago (edited)", "Posted 2 days ago", "edited 3 hours ago" all work.
  lowered = lowered
    .replace(/\s*\(\s*edited\s*\)\s*$/, "")
    .replace(/\s*[·•,\-]\s*edited\s*$/, "")
    .replace(/^(edited|posted|commented|published|updated)\s+/, "")
    .trim();

  const now = Date.now();

  if (lowered === "just now" || lowered === "moments ago" || lowered === "today" || lowered === "now") {
    return now;
  }
  if (lowered === "yesterday") {
    return now - _RELATIVE_TIME_UNIT_MS.day;
  }

  const longMatch = lowered.match(
    /^(a|an|\d+)\s+(second|minute|hour|day|week|month|year)s?\s+ago$/
  );
  if (longMatch) {
    const qty = longMatch[1] === "a" || longMatch[1] === "an" ? 1 : Number(longMatch[1]);
    const unitMs = _RELATIVE_TIME_UNIT_MS[longMatch[2]];
    if (Number.isFinite(qty) && unitMs) {
      return now - qty * unitMs;
    }
  }

  const compactMatch = lowered.match(/^(\d+)\s*(s|sec|m|min|h|d|w|mo|mon|y|yr)s?(?:\s+ago)?$/);
  if (compactMatch) {
    const qty = Number(compactMatch[1]);
    const unit = _COMPACT_UNIT_MAP[compactMatch[2]];
    const unitMs = unit ? _RELATIVE_TIME_UNIT_MS[unit] : null;
    if (Number.isFinite(qty) && unitMs) {
      return now - qty * unitMs;
    }
  }

  return null;
}

function toSafeTimestampMs(timestamp) {
  if (!timestamp) {
    return null;
  }

  // Fast path: ISO-8601 / RFC-2822 / V8-recognised English dates.
  const parsed = new Date(timestamp).getTime();
  if (Number.isFinite(parsed)) {
    return parsed;
  }

  // Fallback: relative timestamps the backend should have normalized but
  // didn't (older fixtures, or new platform paths that bypass normalize).
  return _parseRelativeTimestampMs(timestamp);
}

function normalizeText(text = "") {
  return String(text)
    .replace(/\s+/g, " ")
    .trim();
}

function looksLikeMarketingCopy(text = "") {
  const t = normalizeText(text).toLowerCase();
  if (!t) return false;

  const markers = [
    "try it now",
    "free during beta",
    "beta access",
    "official online editor",
    "official editor",
    "full support for",
    "track your model",
    "track your",
    "easily create",
    "with various templates",
    "various templates",
    "download now",
    "install now",
    "get started",
    "join now",
    "join beta",
    "launch your own",
    "available now",
    "made with",
    "turn ideas into",
    "official app",
    "official website",
    "social media agent",
    "approve the ai posts",
    "publish and analyze posts"
  ];

  if (markers.some((marker) => t.includes(marker))) {
    return true;
  }

  if (/\b(from|via)\s+[a-z0-9-]+\.[a-z]{2,}\b/i.test(t)) {
    return true;
  }

  if (
    /\b(download|install|join|sign up|get started|learn more|check it out|available now)\b/i.test(t) &&
    /\b(beta|official|support|templates|create|editor|model|platform|app|product)\b/i.test(t)
  ) {
    return true;
  }

  if (/^hey[,! ]+[a-z0-9&/ \-]{3,40}[!:]/i.test(t)) {
    return true;
  }

  return false;
}

function looksLikeAnnouncementCopy(text = "") {
  const t = normalizeText(text).toLowerCase();
  if (!t) return false;

  if (/^(introducing|announcing|presenting|meet|launching)\b/i.test(t)) {
    return true;
  }

  const markers = [
    "our next step",
    "towards unified general intelligence",
    "towards general intelligence",
    "first unified",
    "official model",
    "official release",
    "now available",
    "coming soon",
    "we're excited",
    "we are excited",
    "our latest model",
    "our new model",
    "our new editor",
    "our platform",
    "our app",
    "our product"
  ];

  const hits = markers.filter((marker) => t.includes(marker)).length;
  if (hits >= 2) {
    return true;
  }

  if (
    /\b(model|editor|platform|app|product|release|beta)\b/i.test(t) &&
    /\b(official|latest|new|first|unified|launch|introducing|announcing)\b/i.test(t)
  ) {
    return true;
  }

  return false;
}

function looksLikeSocialCardText(text = "") {
  const t = normalizeText(text);
  const lowered = t.toLowerCase();
  if (!lowered) return true;

  const badMarkers = [
    "translated from",
    "show original",
    "show translation",
    "translate post",
    "promoted",
    "sponsored",
    "privacy policy",
    "terms of service",
    "cookie policy"
  ];

  if (badMarkers.some((marker) => lowered.includes(marker))) {
    return true;
  }

  if (/@\w{2,}/.test(t) && /(?:·\s*)?\b\d+\s*(?:s|m|h|d|w)\b/i.test(lowered)) {
    return true;
  }

  if (/(?:\s\d+(?:\.\d+)?[kmb]?){3,}\s*$/i.test(lowered)) {
    return true;
  }

  if (/\b(from|via)\s+[a-z0-9-]+\.[a-z]{2,}\b/i.test(lowered)) {
    return true;
  }

  if (looksLikeMarketingCopy(t) || looksLikeAnnouncementCopy(t)) {
    return true;
  }

  return false;
}

function looksLikeBadGoldenComment(text = "") {
  const t = normalizeText(text).toLowerCase();
  if (!t) return true;

  const badMarkers = [
    "translated from",
    "show original",
    "show translation",
    "translate post",
    "promoted",
    "sponsored",
    "sign up today",
    "cancel anytime",
    "privacy policy",
    "terms of service",
    "cookie policy",
    "social media agent",
    "approve the ai posts",
    "publish and analyze posts",
    "ad new!",
    "create, publish and analyze",
    "log in",
    "sign in",
    "install app",
    "download app"
  ];

  if (badMarkers.some((marker) => t.includes(marker))) {
    return true;
  }

  if (looksLikeMarketingCopy(t) || looksLikeSocialCardText(t) || looksLikeAnnouncementCopy(t)) {
    return true;
  }

  if (t.length < 8) {
    return true;
  }

  if (/^(show|view|translate|translated from|reply|replies|follow|following)\b/.test(t)) {
    return true;
  }

  if (/\$\s?\d+(?:\.\d+)?\s*\/\s*(?:mo|month)/i.test(t)) {
    return true;
  }

  return false;
}

function computeTextQualityPenalty(text = "") {
  const t = normalizeText(text);
  const lowered = t.toLowerCase();

  let penalty = 0;

  if (t.length > 320) penalty += 0.08;
  if (t.length > 500) penalty += 0.12;
  if (t.length > 700) penalty += 0.15;

  const promoHits = [
    "sign up",
    "cancel anytime",
    "sponsored",
    "promoted",
    "social media agent",
    "publish and analyze",
    "approve the ai posts",
    "free during beta",
    "official online editor",
    "full support for",
    "track your",
    "easily create",
    "templates",
    "download",
    "install",
    "join now",
    "get started",
    "introducing",
    "announcing",
    "official model",
    "our next step"
  ].filter((marker) => lowered.includes(marker)).length;
  penalty += promoHits * 0.12;

  const uiHits = [
    "translated from",
    "show original",
    "show translation"
  ].filter((marker) => lowered.includes(marker)).length;
  penalty += uiHits * 0.18;

  if (looksLikeMarketingCopy(t)) {
    penalty += 0.55;
  }

  if (looksLikeSocialCardText(t)) {
    penalty += 0.55;
  }

  if (looksLikeAnnouncementCopy(t)) {
    penalty += 0.65;
  }

  if (/\b(from|via)\s+[a-z0-9-]+\.[a-z]{2,}\b/i.test(lowered)) {
    penalty += 0.2;
  }

  if (/(?:\s\d+(?:\.\d+)?[kmb]?){3,}\s*$/i.test(lowered)) {
    penalty += 0.2;
  }

  return Math.min(0.95, penalty);
}

function computeAuthenticityBoost(text = "") {
  const t = normalizeText(text);
  const lowered = t.toLowerCase();
  let boost = 0;

  const hasSentencePunctuation = /[.!?。！？]/.test(t);
  const hasCommaLike = /[,，:：;；]/.test(t);
  const wordCount = t.split(/\s+/).filter(Boolean).length;

  if (wordCount >= 8) boost += 0.08;
  if (wordCount >= 15) boost += 0.06;
  if (hasSentencePunctuation) boost += 0.08;
  if (hasCommaLike) boost += 0.04;

  if (/^(i|we|they|he|she|it|this|that|and then|honestly|personally)\b/i.test(lowered)) {
    boost += 0.08;
  }

  if (looksLikeMarketingCopy(t) || looksLikeSocialCardText(t) || looksLikeAnnouncementCopy(t)) {
    boost -= 0.2;
  }

  return Math.max(-0.2, Math.min(0.25, boost));
}

const TRAILING_AUTHOR_STOPWORDS = new Set([
  "samsung", "galaxy", "hisense", "sony", "lg", "tv", "smart", "qled",
  "oled", "review", "reviews", "customer", "confirmed", "purchase", "authentic"
]);

function stripWrappingQuotes(text = "") {
  return normalizeText(String(text).replace(/^["“”'‘’]+|["“”'‘’]+$/g, "").trim());
}

function looksLikeHumanName(text = "") {
  const t = stripWrappingQuotes(text);
  if (!t || t.length > 40) return false;
  const words = t.split(/\s+/).filter(Boolean);
  if (words.length < 1 || words.length > 3) return false;
  if (words.some((word) => /\d/.test(word))) return false;
  if (words.some((word) => TRAILING_AUTHOR_STOPWORDS.has(word.toLowerCase()))) return false;
  if (!words.every((word) => /^[A-Z][A-Za-z'’-]+$/.test(word))) return false;
  if (words.length === 1 && t.length < 5) return false;
  return true;
}

function stripKnownAuthorSuffix(text = "", author = "") {
  const t = stripWrappingQuotes(text);
  const a = normalizeText(author);
  if (!t || !a) return t;
  const escaped = a.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const re = new RegExp(`^(.*?)(?:\\s*[\\-–—|·,:]\\s*|\\s+)${escaped}$`, "i");
  const match = t.match(re);
  if (!match) return t;
  const body = normalizeText(match[1] || "");
  return body.length >= 24 ? body : t;
}

function stripTrailingAuthorLikeSuffix(text = "", author = "") {
  let t = stripKnownAuthorSuffix(text, author);
  const patterns = [
    /^(.*?[.!?…"”'])\s+([A-Z][A-Za-z'’-]+(?:\s+[A-Z][A-Za-z'’-]+){1,2})$/,
    /^(.*?)\s+[\-–—|·,:]\s*([A-Z][A-Za-z'’-]+(?:\s+[A-Z][A-Za-z'’-]+){0,2})$/
  ];

  for (const pattern of patterns) {
    const match = t.match(pattern);
    if (!match) continue;
    const body = normalizeText(match[1] || "");
    const maybeAuthor = normalizeText(match[2] || "");
    if (body.length < 24) continue;
    if (!looksLikeHumanName(maybeAuthor)) continue;
    return body;
  }

  return t;
}

function getCanonicalCommentText(comment) {
  const rawText = typeof comment === "string" ? comment : comment?.text || "";
  const author = typeof comment === "string" ? "" : normalizeText(comment?.author || comment?.user?.display_name || "");
  return normalizeText(stripTrailingAuthorLikeSuffix(rawText, author)).toLowerCase();
}

function tokenSet(text = "") {
  return new Set(
    normalizeText(text)
      .toLowerCase()
      .split(/[^a-z0-9\u4e00-\u9fff]+/i)
      .filter((token) => token.length >= 2)
  );
}

function overlapRatio(a = "", b = "") {
  const aSet = tokenSet(a);
  const bSet = tokenSet(b);
  if (!aSet.size || !bSet.size) return 0;

  let intersection = 0;
  for (const token of aSet) {
    if (bSet.has(token)) intersection += 1;
  }

  return intersection / Math.max(1, Math.min(aSet.size, bSet.size));
}

function areNearDuplicateComments(a, b) {
  const textA = getCanonicalCommentText(a);
  const textB = getCanonicalCommentText(b);
  if (!textA || !textB) return false;
  if (textA === textB) return true;

  const minLen = Math.min(textA.length, textB.length);
  if (minLen >= 48 && (textA.includes(textB) || textB.includes(textA))) {
    return true;
  }

  if (minLen < 30) return false;

  return overlapRatio(textA, textB) >= 0.9;
}

function commentRichness(comment) {
  const author = normalizeText(comment?.author || comment?.user?.display_name || "");
  const timestamp = normalizeText(comment?.timestamp || "");
  const likes = toSafeNumber(comment?.likes, 0);
  const text = getCanonicalCommentText(comment);
  return (author ? 3 : 0) + (timestamp ? 2 : 0) + (likes > 0 ? 1 : 0) + Math.min(2, Math.floor(text.length / 120));
}

function dedupeByText(comments = []) {
  const result = [];

  for (const comment of comments) {
    const key = getCanonicalCommentText(comment);
    if (!key) continue;

    const dupIndex = result.findIndex((existing) => areNearDuplicateComments(existing, comment));
    if (dupIndex === -1) {
      result.push(comment);
      continue;
    }

    const existing = result[dupIndex];

    const existingLikes = toSafeNumber(existing?.likes, 0);
    const newLikes = toSafeNumber(comment?.likes, 0);

    const existingRichness = commentRichness(existing);
    const newRichness = commentRichness(comment);

    const existingTextLength = getCanonicalCommentText(existing).length;
    const newTextLength = getCanonicalCommentText(comment).length;

    const keepNew =
      newLikes > existingLikes ||
      (
        newLikes === existingLikes &&
        (
          newRichness > existingRichness ||
          (
            newRichness === existingRichness &&
            newTextLength < existingTextLength
          )
        )
      );

    if (keepNew) {
      result[dupIndex] = comment;
    }
  }

  return result;
}

function getSentimentTone(comment) {
  const tone = String(comment?.sentimentTone || "").toLowerCase().trim();
  return tone || null;
}

// Higher = more "opposite" to baseTone, used to prefer informative contrast
// when picking slot 2+ in pass 1. Returns 0 when tones match or info is missing.
function getToneOpposition(targetTone, baseTone) {
  if (!targetTone || !baseTone) return 1;
  if (targetTone === baseTone) return 0;

  const isPolar = (t) => t === "positive" || t === "negative";
  const isPolarOpposite =
    (baseTone === "positive" && targetTone === "negative") ||
    (baseTone === "negative" && targetTone === "positive");

  if (isPolarOpposite) return 3;
  if (isPolar(targetTone) && !isPolar(baseTone)) return 3;
  if (targetTone === "mixed") return 2;
  if (targetTone === "neutral") return 1;
  return 0;
}

// Score floor for pass 1 candidates, expressed as a ratio of selected[0]'s score.
// Tight on small comment pools (avoid letting low-quality minority comments through),
// loose on large pools (where long-tail likes distributions push minority tones to
// low absolute scores even when their content is strong).
function computePass1ScoreFloorRatio(commentCount) {
  const n = Math.max(0, Number(commentCount) || 0);
  if (n <= 10) return 0.40;
  if (n >= 30) return 0.15;
  const t = (n - 10) / 20;
  return 0.40 - 0.25 * t;
}

function isTextDiverseFromAll(comment, selected) {
  return selected.every((existing) => !areNearDuplicateComments(existing, comment));
}

function selectDiverseTopComments(comments = [], maxCount = 2) {
  const selected = [];
  if (!comments.length || maxCount <= 0) return selected;

  // First pick is always the top-scored comment (input is pre-sorted).
  selected.push(comments[0]);
  if (maxCount === 1) return selected;

  const baseTone = getSentimentTone(selected[0]);
  const baseScore = Number.isFinite(selected[0]?.finalScore) ? selected[0].finalScore : 0;
  const floorRatio = computePass1ScoreFloorRatio(comments.length);
  const scoreFloor = baseScore * floorRatio;

  // Pass 1: prefer the candidate whose tone is most "opposite" to selected[0],
  // breaking ties by score. Apply a quality floor so likes=0 trash can't sneak in.
  while (selected.length < maxCount) {
    const ranked = [];
    for (const comment of comments) {
      if (selected.includes(comment)) continue;
      if (!isTextDiverseFromAll(comment, selected)) continue;
      const score = Number.isFinite(comment.finalScore) ? comment.finalScore : 0;
      if (score < scoreFloor) continue;

      const tone = getSentimentTone(comment);
      const sameAsAnySelected = selected.some(
        (existing) => getSentimentTone(existing) === tone && tone
      );
      if (sameAsAnySelected) continue;

      const opposition = getToneOpposition(tone, baseTone);
      ranked.push({ comment, opposition, score });
    }
    if (!ranked.length) break;

    ranked.sort((a, b) => {
      if (a.opposition !== b.opposition) return b.opposition - a.opposition;
      return b.score - a.score;
    });
    selected.push(ranked[0].comment);
  }

  // Pass 2: drop the tone constraint and the score floor, keep text diversity.
  if (selected.length < maxCount) {
    for (const comment of comments) {
      if (selected.includes(comment)) continue;
      if (!isTextDiverseFromAll(comment, selected)) continue;
      selected.push(comment);
      if (selected.length >= maxCount) break;
    }
  }

  // Pass 3: fill any remaining slot in score order.
  if (selected.length < maxCount) {
    for (const comment of comments) {
      if (selected.includes(comment)) continue;
      selected.push(comment);
      if (selected.length >= maxCount) break;
    }
  }

  return selected.slice(0, maxCount);
}

export function rankAndExtractGoldenComments(comments, llmPositivity, pageUrl = "") {
  const now = Date.now();
  const GRAVITY = 1.2;
  const WINDOW_HOURS = 24;

  const safePositivity = Math.max(0, Math.min(1, toSafeNumber(llmPositivity, 0.5)));

  const filteredComments = (comments || []).filter((c) => {
    const text = typeof c === "string" ? c : c?.text || "";
    return !looksLikeBadGoldenComment(text);
  });

  const cleanedComments = dedupeByText(filteredComments);

  const burstDecision = shouldUseBurstRanking(cleanedComments, pageUrl);
  // alpha in [0, 1] is the temporal-confidence weight that scales the time
  // factors (D, T) in the unified formula:
  //   S(c) = Q(c) * (1 + L(c)) * (1 + alpha*D(c)) * (Δ+2)^(-alpha*GRAVITY)
  // alpha = 1 is the legacy burst case; alpha = 0 collapses to S = Q(1+L);
  // intermediate values smoothly attenuate burst influence on `generic` sites.
  const alpha = Number.isFinite(burstDecision.alpha) ? burstDecision.alpha : 0;

  const processedComments = cleanedComments.map((c) => {
    const normalized =
      typeof c === "string"
        ? {
            text: c,
            likes: 0,
            timestamp: null
          }
        : {
            ...c,
            text: c?.text || "",
            likes: toSafeNumber(c?.likes, 0),
            timestamp: c?.timestamp || null
          };

    return {
      ...normalized,
      text: normalizeText(stripTrailingAuthorLikeSuffix(normalized.text, normalized.author || normalized?.user?.display_name || "")),
      likes: toSafeNumber(normalized.likes, 0),
      timeMs: toSafeTimestampMs(normalized.timestamp)
    };
  });

  processedComments.forEach((target) => {
    const safeTextLength = typeof target.text === "string" ? target.text.length : 0;

    const lengthScore = Math.min(1, safeTextLength / 260);
    const textPenalty = computeTextQualityPenalty(target.text);
    const authenticityBoost = computeAuthenticityBoost(target.text);

    const qualityBase = Math.max(
      0.03,
      (lengthScore * 0.50) + (safePositivity * 0.15) + 0.20 + authenticityBoost - textPenalty
    );

    const likeWeight = Math.log10(Math.max(0, target.likes) + 1);

    let densityWeight = 0;
    let decayWeight = 1;

    if (alpha > 0 && target.timeMs != null) {
      let localCount = 0;

      processedComments.forEach((other) => {
        if (other.timeMs == null) return;
        const diffHours = Math.abs(target.timeMs - other.timeMs) / (1000 * 60 * 60);
        if (Number.isFinite(diffHours) && diffHours <= WINDOW_HOURS) {
          localCount++;
        }
      });

      // alpha-weighted density: at alpha=1 this is log10(N+1) (legacy burst);
      // at alpha=0.5 the density bonus is halved; at alpha=0 the term
      // collapses to 0 and (1 + densityWeight) becomes 1.
      densityWeight = alpha * Math.log10(localCount + 1);

      const ageDaysRaw = (now - target.timeMs) / (1000 * 60 * 60 * 24);
      const ageDays = Number.isFinite(ageDaysRaw) ? Math.max(0, ageDaysRaw) : 0;
      // alpha-weighted decay exponent: at alpha=1 this is the legacy
      // (Δ+2)^(-GRAVITY); at alpha=0 the exponent is 0 so decayWeight = 1
      // (no time decay), smoothly disabling the factor.
      decayWeight = 1 / Math.pow(ageDays + 2, alpha * GRAVITY);
    }

    const rawFinalScore =
      qualityBase * (1 + likeWeight) * (1 + densityWeight) * decayWeight;

    target.finalScore = Number.isFinite(rawFinalScore) ? rawFinalScore : 0;
    target.densityWeight = Number.isFinite(densityWeight) ? densityWeight : 0;
    target.decayWeight = Number.isFinite(decayWeight) ? decayWeight : 1;
  });

  processedComments.sort((a, b) => {
    const aScore = Number.isFinite(a.finalScore) ? a.finalScore : 0;
    const bScore = Number.isFinite(b.finalScore) ? b.finalScore : 0;

    if (bScore !== aScore) {
      return bScore - aScore;
    }

    const likeDiff = toSafeNumber(b.likes, 0) - toSafeNumber(a.likes, 0);
    if (likeDiff !== 0) {
      return likeDiff;
    }

    return Math.abs((a.text || "").length - 140) - Math.abs((b.text || "").length - 140);
  });

  const topComments = selectDiverseTopComments(processedComments, 2);

  const avgDensity =
    processedComments.reduce((acc, c) => acc + (Number.isFinite(c.densityWeight) ? c.densityWeight : 0), 0) /
    (processedComments.length || 1);

  const avgDecay =
    processedComments.reduce((acc, c) => acc + (Number.isFinite(c.decayWeight) ? c.decayWeight : 1), 0) /
    (processedComments.length || 1);

  // Headline 5-pt sentiment score, weighted by ranking finalScore so a
  // high-signal negative review pulls the verdict harder than a one-word
  // "meh". Distribution bars stay objective per RANKING_ALGORITHM §8.4 —
  // only this aggregated number is weighted. Mixed maps to the neutral
  // pivot. Returns null when no comment carries both a tone and a usable
  // weight, in which case the UI falls back to the distribution formula.
  const TONE_VALUES = { positive: 5, neutral: 3, mixed: 3, negative: 1 };
  let toneWeightedSum = 0;
  let toneWeightTotal = 0;
  for (const c of processedComments) {
    const tone = String(c.sentimentTone || "").toLowerCase();
    const v = TONE_VALUES[tone];
    if (v == null) continue;
    const w = Number.isFinite(c.finalScore) ? c.finalScore : 0;
    if (w <= 0) continue;
    toneWeightedSum += w * v;
    toneWeightTotal += w;
  }
  const weightedSentimentScore =
    toneWeightTotal > 0 ? toneWeightedSum / toneWeightTotal : null;

  return {
    topComments,
    avgDensity,
    avgDecay,
    burstDecision,
    weightedSentimentScore
  };
}