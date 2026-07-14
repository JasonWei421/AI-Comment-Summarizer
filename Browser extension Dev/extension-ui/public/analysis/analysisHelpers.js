// ----------------------------------------------------
// General analysis helpers
// ----------------------------------------------------
export const isInternalBrowserPage = (url) => {
  if (!url || typeof url !== "string") return true;
  return (
    url.startsWith("chrome://") ||
    url.startsWith("edge://") ||
    url.startsWith("about:") ||
    url.startsWith("chrome-extension://")
  );
};

const generateId = (prefix) => {
  if (typeof crypto !== "undefined" && crypto.randomUUID) {
    return crypto.randomUUID();
  }
  return `${prefix}_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`;
};

export const generateTaskId = () => generateId("task");

export const generateSessionId = () => generateId("session");

export const estimatePayloadBytes = (value) => {
  try {
    return new Blob([JSON.stringify(value ?? null)]).size;
  } catch {
    return -1;
  }
};

const trimText = (value, maxLength = 800) => {
  const text = typeof value === "string" ? value.trim() : "";
  if (!text) return "";
  return text.length > maxLength ? `${text.slice(0, maxLength - 3)}...` : text;
};

// ----------------------------------------------------
// Behavior radar helpers
// ----------------------------------------------------
const clampScore = (value) => Math.max(0, Math.min(100, Math.round(value)));

const prettifyEnumLabel = (value, fallback = "Mixed") => {
  const raw = String(value || "").trim();
  if (!raw) return fallback;

  const normalized = raw.toLowerCase();
  const predefined = {
    mixed_audience: "Mixed audience",
    general_audience: "General audience",
    experienced_users: "Experienced users",
    newcomers: "Newcomers",
    low_consensus: "Low consensus",
    medium_consensus: "Medium consensus",
    high_consensus: "High consensus",
    meme_heavy: "Meme-heavy",
    emotionally_expressive: "Emotionally expressive",
    highly_current: "Highly current",
    temporal_mixed: "Mixed relevance"
  };

  if (predefined[normalized]) {
    return predefined[normalized];
  }

  return raw
    .replace(/[_-]+/g, " ")
    .replace(/\b\w/g, (char) => char.toUpperCase());
};

const mapLevelToScore = (value, fallback = 50) => {
  const v = (value || "").toLowerCase().trim();

  const table = {
    low: 28,
    medium: 58,
    high: 84,
    mixed: 55,

    low_consensus: 30,
    medium_consensus: 58,
    high_consensus: 82,

    historical: 24,
    outdated: 24,
    current: 84,
    highly_current: 90,

    reactive: 72,
    analytical: 68,
    advisory: 62,
    debative: 78,
    debate_heavy: 78,

    formal: 62,
    casual: 54,
    meme_heavy: 44,
    professional: 78,
    emotionally_expressive: 52
  };

  return table[v] ?? fallback;
};

const mapExpertiseScore = (behavioralProfile = {}) => {
  let score = mapLevelToScore(behavioralProfile.expertise_level, 60);
  const text = `${behavioralProfile.expertise || ""} ${behavioralProfile.profile_summary || ""}`.toLowerCase();

  if (text.includes("expert") || text.includes("advanced") || text.includes("technical")) score += 10;
  if (text.includes("basic") || text.includes("beginner") || text.includes("casual")) score -= 8;

  return clampScore(score);
};

const mapConstructivenessScore = (behavioralProfile = {}) => {
  let score = mapLevelToScore(behavioralProfile.constructiveness_level, 55);
  const tone = (behavioralProfile.cultural_tone || "").toLowerCase().trim();

  if (tone === "professional") score += 6;
  if (tone === "meme_heavy") score -= 10;
  if (tone === "emotionally_expressive") score -= 4;

  return clampScore(score);
};

const mapConsensusScore = (behavioralProfile = {}, context = {}) => {
  let score = mapLevelToScore(behavioralProfile.consensus_level, 55);
  const engagementPattern = `${context.engagement_pattern || ""}`.toLowerCase();

  if (engagementPattern.includes("debate") || engagementPattern.includes("divisive") || engagementPattern.includes("controvers")) {
    score -= 10;
  }
  if (engagementPattern.includes("consensus") || engagementPattern.includes("agreement")) {
    score += 8;
  }

  return clampScore(score);
};

const mapDiscussionIntensityScore = (behavioralProfile = {}, context = {}) => {
  const style = (behavioralProfile.discussion_style || "").toLowerCase().trim();
  const engagementText = (behavioralProfile.engagement || "").toLowerCase().trim();
  const engagementPattern = `${context.engagement_pattern || ""}`.toLowerCase();

  let score = mapLevelToScore(style, 58);

  if (engagementText.includes("high") || engagementText.includes("active")) score += 8;
  if (engagementText.includes("low") || engagementText.includes("passive")) score -= 8;

  if (engagementPattern.includes("debate") || engagementPattern.includes("argument") || engagementPattern.includes("controvers")) score += 10;
  if (engagementPattern.includes("q&a") || engagementPattern.includes("question") || engagementPattern.includes("advice")) score += 6;
  if (engagementPattern.includes("fragmented chatter")) score -= 10;

  return clampScore(score);
};

const mapTemporalRelevanceScore = (behavioralProfile = {}, context = {}) => {
  const direct = (behavioralProfile.temporal_relevance || "").toLowerCase().trim();
  const contextual = (context.temporal_validity || "").toLowerCase().trim();

  if (direct) {
    return clampScore(mapLevelToScore(direct, 55));
  }

  if (contextual === "current") return 84;
  if (contextual === "outdated") return 24;
  if (contextual === "mixed") return 55;

  return 55;
};

export const buildBehaviorRadarFromLLM = (behavioralProfile = {}, context = {}) => {
  const labels = [
    "Expertise",
    "Constructiveness",
    "Consensus",
    "Discussion Intensity",
    "Temporal Relevance"
  ];

  return {
    labels,
    scores: [
      mapExpertiseScore(behavioralProfile),
      mapConstructivenessScore(behavioralProfile),
      mapConsensusScore(behavioralProfile, context),
      mapDiscussionIntensityScore(behavioralProfile, context),
      mapTemporalRelevanceScore(behavioralProfile, context)
    ]
  };
};

const buildBehaviorSubtitle = () => ({
  summary:
    "Who is participating here, what they care about, and how this discussion behaves as a community.",
  segments:
    "Likely audience groups inferred from repeated themes, language, and participation style.",
  traits:
    "Short labels that summarize tone, expertise, confidence, consensus, and temporal relevance.",
  narrative:
    "Longer notes explaining how people are interacting and what is specific to this platform."
});

const buildSentimentSubtitle = () => ({
  summary:
    "A compact read on the emotional direction of the discussion and how trustworthy that signal is.",
  gauge:
    "Positive, neutral, and negative shares are calculated from the backend sentiment distribution."
});

const normalizeSentimentDistribution = (distribution = {}, fallbackPositive = 0.5) => {
  const hasTone = (key) => Object.prototype.hasOwnProperty.call(distribution || {}, key);
  const readTone = (key, fallback = 0) => {
    const value = Number(distribution?.[key]);
    if (!Number.isFinite(value) || value < 0) return fallback;
    return value > 1 ? value / 100 : value;
  };

  const positive = readTone("positive", Number(fallbackPositive) || 0);
  const negative = readTone("negative", 0);
  const hasPositive = hasTone("positive");
  const hasNeutral = hasTone("neutral");
  const hasNegative = hasTone("negative");
  const neutralFallback =
    hasPositive && hasNegative && !hasNeutral && positive + negative > 0 && positive + negative < 1
      ? 1 - positive - negative
      : 0;
  const neutral = readTone("neutral", neutralFallback);
  const negativeFallback =
    hasPositive && !hasNeutral && !hasNegative && positive > 0 && positive < 1
      ? 1 - positive
      : negative;
  const adjustedNegative = readTone("negative", negativeFallback);
  const total = positive + neutral + adjustedNegative;

  if (total <= 0) {
    return { positive: 0, neutral: 1, negative: 0 };
  }

  return {
    positive: positive / total,
    neutral: neutral / total,
    negative: adjustedNegative / total
  };
};

// ----------------------------------------------------
// Storage-safe insight payload builder
// ----------------------------------------------------
export const buildStorageSafeInsights = ({
  result,
  raw,
  summary,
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
}) => {
  const sentimentDistribution = normalizeSentimentDistribution(
    raw.sentiment?.tone_distribution || {},
    positiveScore
  );

  // Vendor-reported coverage stats from review-platform adapters
  // (Bazaarvoice, PowerReviews, Yotpo, Trustpilot). The popup's
  // "Comments analyzed: N (i)" tooltip needs this to explain gaps like
  // "18 with text, 45 rating-only, 63 total" on Costco-style products.
  // Stored as a tiny structured object — `vendor` is omitted from the
  // storage-safe copy because the UI doesn't render it; only the three
  // numeric fields the tooltip actually shows.
  const rawCoverage =
    result && typeof result.coverage === "object" && result.coverage !== null
      ? result.coverage
      : null;
  const coverage = rawCoverage
    ? {
        total: Number(rawCoverage.total || 0),
        with_text: Number(rawCoverage.with_text || 0),
        ratings_only: Number(rawCoverage.ratings_only || 0)
      }
    : null;

  // Surfaced when deep mode auto-located the focused post on a /feed/
  // page by parsing raw_html — the popup renders a "we analyzed the post
  // you opened" banner so users understand the result is for one card,
  // not the whole feed. Empty/null when deep ran on a real post URL.
  const synthesizedPostUrl =
    typeof result?.linkedin_synthesized_post_url === "string"
    && result.linkedin_synthesized_post_url
      ? result.linkedin_synthesized_post_url
      : null;

  return {
    analysisMode: result.analysisMode || (isDeepMode ? "deep_comments" : "basic"),
    taskId: result.task_id || taskId,
    sessionId,
    warning: mergedWarning,
    coverage,
    linkedinSynthesizedPostUrl: synthesizedPostUrl,
    fetchDiagnostic: diagnostic
      ? {
          mode: diagnostic.mode || "",
          loaded_comment_count: diagnostic.loaded_comment_count || 0,
          recommended_action: diagnostic.recommended_action || "",
          message: diagnostic.message || ""
        }
      : null,

    summary: trimText(summary || raw.summary || "No summary returned.", 2400),

    // Display score as a per-page relative impact (top comment = 100). This
    // keeps the displayed magnitude comparable across pages even when burst
    // ranking on old discussions compresses raw finalScore (e.g. a 7-day-old
    // Reddit thread produces raw scores ~5x smaller than a fresh page).
    goldenComments: (() => {
      const golden = (topComments || []).slice(0, 2);
      const topRef = Number.isFinite(golden[0]?.finalScore) ? golden[0].finalScore : 0;
      return golden.map((c) => {
        const rawScore = Number.isFinite(c?.finalScore) ? c.finalScore : 0;
        const displayScore = topRef > 0 ? Math.round((rawScore / topRef) * 100) : 0;
        return {
          text: trimText(c?.text || "", 1000),
          likes: Number.isFinite(Number(c?.likes)) ? Number(c.likes) : 0,
          score: displayScore,
          truncatedByPlatform: Boolean(c?.metadata?.truncated_by_platform)
        };
      });
    })(),

    sentiment: {
      score: Math.round(positiveScore * 100),
      distribution: sentimentDistribution,
      // Headline 5-pt verdict weighted by ranking finalScore. null when the
      // ranker couldn't pair tones with weights — the gauge then falls back
      // to its distribution-based formula. Rounded to 2 decimals to keep
      // chrome.storage payloads tight; the gauge re-formats to 1 decimal.
      weightedScore: Number.isFinite(weightedSentimentScore)
        ? Math.round(weightedSentimentScore * 100) / 100
        : null,
      pattern: dynamicPattern,
      validity: dynamicValidity,
      subtitles: buildSentimentSubtitle()
    },

    behavior: {
      demographics: behavioralProfile.demographics || "General Audience",
      expertise: behavioralProfile.expertise || behavioralProfile.expertise_level || "Mixed Levels",
      engagement: behavioralProfile.engagement || behavioralProfile.discussion_style || "Normal",
      labels: Array.isArray(radar?.labels) ? radar.labels : [],
      scores: Array.isArray(radar?.scores) ? radar.scores : [],

      audienceSegments: Array.isArray(audienceProfile) ? audienceProfile.slice(0, 5) : [],
      audienceOrientationLabel: prettifyEnumLabel(
        behavioralProfile.audience_orientation,
        "Mixed audience"
      ),
      discussionStyleLabel: prettifyEnumLabel(
        behavioralProfile.discussion_style,
        "Mixed"
      ),
      culturalToneLabel: prettifyEnumLabel(
        behavioralProfile.cultural_tone,
        "Mixed"
      ),
      constructivenessLabel: prettifyEnumLabel(
        behavioralProfile.constructiveness_level,
        "Medium"
      ),
      consensusLabel: prettifyEnumLabel(
        behavioralProfile.consensus_level,
        "Medium consensus"
      ),
      temporalRelevanceLabel: prettifyEnumLabel(
        behavioralProfile.temporal_relevance || contextProfile?.temporal_validity,
        "Mixed relevance"
      ),

      audienceOrientation: behavioralProfile.audience_orientation || "mixed_audience",
      discussionStyle: behavioralProfile.discussion_style || "mixed",
      expertiseLevel: behavioralProfile.expertise_level || "mixed",
      constructivenessLevel: behavioralProfile.constructiveness_level || "medium",
      consensusLevel: behavioralProfile.consensus_level || "medium_consensus",
      temporalRelevance: behavioralProfile.temporal_relevance || "mixed",
      culturalTone: behavioralProfile.cultural_tone || "mixed",
      profileSummary: trimText(
        behavioralProfile.profile_summary ||
          "The discussion shows mixed participation patterns and moderate topic familiarity.",
        1200
      ),
      confidence: behavioralProfile.confidence || "medium",
      confidenceLabel: prettifyEnumLabel(behavioralProfile.confidence, "Medium"),
      engagementPattern: trimText(contextProfile?.engagement_pattern || "", 900),
      platformNotes: trimText(contextProfile?.platform_notes || "", 900),
      subtitles: buildBehaviorSubtitle()
    }
  };
};
