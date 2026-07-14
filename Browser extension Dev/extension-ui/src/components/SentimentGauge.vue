<script setup>
import { computed } from 'vue';

const props = defineProps({
  sentimentScore: Number,
  sentimentDistribution: {
    type: Object,
    default: () => null
  },
  // 5-pt verdict weighted by ranking finalScore. When provided, replaces
  // the unweighted distribution formula for the headline number; the
  // % bars below stay objective either way (per RANKING_ALGORITHM §8.4).
  weightedScore: {
    type: Number,
    default: null
  },
  sentimentPattern: String,
  sentimentSubtitle: String
});

const normalizeDistribution = (distribution, fallbackScore) => {
  const hasTone = (key) => Object.prototype.hasOwnProperty.call(distribution || {}, key);
  const readTone = (key, fallback = 0) => {
    const value = Number(distribution?.[key]);
    if (!Number.isFinite(value) || value < 0) return fallback;
    return value > 1 ? value / 100 : value;
  };

  const fallbackPositive = Number.isFinite(Number(fallbackScore))
    ? Number(fallbackScore) / 100
    : 0.5;
  const positive = readTone('positive', fallbackPositive);
  const negative = readTone('negative', 0);
  const hasPositive = hasTone('positive');
  const hasNeutral = hasTone('neutral');
  const hasNegative = hasTone('negative');
  const neutralFallback =
    hasPositive && hasNegative && !hasNeutral && positive + negative > 0 && positive + negative < 1
      ? 1 - positive - negative
      : 0;
  const neutral = readTone('neutral', neutralFallback);
  const negativeFallback =
    hasPositive && !hasNeutral && !hasNegative && positive > 0 && positive < 1
      ? 1 - positive
      : negative;
  const adjustedNegative = readTone('negative', negativeFallback);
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

// Per-tone metadata. The legend, the % labels, and the bar segments all
// pull from the same array so adding/reordering tones happens in one place.
const tones = computed(() => {
  const distribution = normalizeDistribution(
    props.sentimentDistribution,
    props.sentimentScore
  );

  return [
    { key: 'positive', label: 'Positive', cssVar: 'var(--color-sentiment-positive)', value: distribution.positive },
    { key: 'neutral',  label: 'Neutral',  cssVar: 'var(--color-sentiment-neutral)',  value: distribution.neutral  },
    { key: 'negative', label: 'Negative', cssVar: 'var(--color-sentiment-negative)', value: distribution.negative }
  ];
});

// Hero "mood + score" pair shown above the bar. The mood label flips based
// on which tone dominates — gives the user a one-glance verdict before they
// scan the percentages.
const moodSummary = computed(() => {
  const all = tones.value;
  const sorted = [...all].sort((a, b) => b.value - a.value);
  const top = sorted[0];
  const second = sorted[1];

  // 5-pt sentiment score. Prefer the ranking-weighted score from props so a
  // high-signal negative review pulls the verdict harder than a one-word
  // "meh"; fall back to the unweighted distribution formula when the ranker
  // couldn't pair tones with weights (older payloads, empty per_comment).
  const weighted = Number(props.weightedScore);
  const score = Number.isFinite(weighted) && weighted >= 1 && weighted <= 5
    ? weighted
    : (all[0].value * 5) + (all[1].value * 3) + (all[2].value * 1);

  let mood = top?.label || 'Mixed';
  // Within ~10 pts of each other → call it "Mixed" rather than declaring a
  // narrow winner. Otherwise the ribbon flips between Positive/Negative on
  // borderline cases and looks unstable.
  if (top && second && Math.abs(top.value - second.value) < 0.1) {
    mood = 'Mixed';
  }

  return {
    score: score.toFixed(1),
    mood,
    moodKey: mood.toLowerCase()
  };
});

const formatPercent = (value) => `${Math.round(value * 100)}%`;

// Bar segments use min-width: 0 with a tiny floor so a 0.3% slice still
// renders a visible sliver rather than collapsing entirely.
const segmentStyle = (tone) => ({
  flexGrow: tone.value,
  flexBasis: 0,
  minWidth: tone.value > 0 ? '4px' : '0',
  background: tone.cssVar
});

// % labels above the bar use the same flex distribution so they stay
// horizontally centered on their corresponding segment, no manual
// positioning needed.
const labelStyle = (tone) => ({
  flexGrow: tone.value,
  flexBasis: 0,
  color: tone.cssVar
});
</script>

<template>
  <div class="sentiment-distribution">
    <!-- Hero strip: numeric verdict + mood label, side by side. Replaces the
         old "Sentiment Distribution" heading + free-floating chart. -->
    <div class="sentiment-hero">
      <span class="sentiment-score" :data-mood="moodSummary.moodKey">
        {{ moodSummary.score }}
        <span class="sentiment-score-suffix">/ 5</span>
      </span>
      <span class="sentiment-mood" :data-mood="moodSummary.moodKey">
        {{ moodSummary.mood }}
      </span>
    </div>

    <p v-if="sentimentSubtitle" class="distribution-subtitle">
      {{ sentimentSubtitle }}
    </p>

    <!-- % labels stacked directly above each segment, sharing the same
         flex-grow proportions so each number sits over its slice. -->
    <div class="distribution-percentages" aria-hidden="true">
      <span
        v-for="tone in tones"
        :key="`pct-${tone.key}`"
        class="distribution-percent"
        :style="labelStyle(tone)"
      >
        {{ formatPercent(tone.value) }}
      </span>
    </div>

    <div
      class="distribution-bar"
      role="img"
      :aria-label="tones.map((tone) => `${tone.label} ${formatPercent(tone.value)}`).join(', ')"
    >
      <span
        v-for="tone in tones"
        :key="tone.key"
        class="distribution-segment"
        :style="segmentStyle(tone)"
      />
    </div>

    <!-- Dot legend replaces the previous +/-/! glyph row. Plain colored
         dots are unambiguous and align with how every other charting UI
         treats categorical legends. -->
    <div class="distribution-legend">
      <span
        v-for="tone in tones"
        :key="`legend-${tone.key}`"
        class="legend-item"
      >
        <span
          class="legend-dot"
          :style="{ background: tone.cssVar }"
          aria-hidden="true"
        ></span>
        {{ tone.label }}
      </span>
    </div>

    <p v-if="sentimentPattern" class="sentiment-text">
      {{ sentimentPattern }}
    </p>
  </div>
</template>

<style scoped>
.sentiment-distribution {
  text-align: left;
}

/* ─── Hero (score + mood) ──────────────────────────────────────────── */
.sentiment-hero {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--space-2);
  margin-bottom: var(--space-3);
}

.sentiment-score {
  font-size: var(--fs-display);
  font-weight: var(--fw-bold);
  letter-spacing: -0.02em;
  color: var(--color-text-primary);
  line-height: 1;
}

.sentiment-score-suffix {
  font-size: var(--fs-body);
  font-weight: var(--fw-medium);
  color: var(--color-text-muted);
  margin-left: 2px;
}

/* Mood pill — tinted background that matches the dominant tone. Restricted
   to this component so the sentiment palette doesn't leak into card chrome
   elsewhere. */
.sentiment-mood {
  font-size: var(--fs-body-sm);
  font-weight: var(--fw-bold);
  letter-spacing: 0.02em;
  text-transform: uppercase;
  padding: 4px 10px;
  border-radius: var(--radius-pill);
  background: var(--color-state-neutral-bg);
  color: var(--color-text-secondary);
}

.sentiment-mood[data-mood="positive"] {
  background: rgba(34, 197, 94, 0.12);
  color: #15803d;
}
.sentiment-mood[data-mood="negative"] {
  background: rgba(239, 68, 68, 0.12);
  color: #b91c1c;
}
.sentiment-mood[data-mood="neutral"],
.sentiment-mood[data-mood="mixed"] {
  background: rgba(245, 158, 11, 0.14);
  color: #b45309;
}

.distribution-subtitle {
  font-size: var(--fs-caption);
  color: var(--color-text-muted);
  margin: 0 0 var(--space-2) 0;
  line-height: 1.45;
}

/* ─── % labels above the bar ──────────────────────────────────────────
   Each label and the matching bar segment share `flex-grow: tone.value` so
   the label centers on its segment regardless of distribution. */
.distribution-percentages {
  display: flex;
  width: 100%;
  margin-bottom: 4px;
  font-size: var(--fs-caption);
  font-weight: var(--fw-bold);
  line-height: 1;
}

.distribution-percent {
  text-align: center;
  white-space: nowrap;
}

/* ─── Bar ──────────────────────────────────────────────────────────── */
.distribution-bar {
  display: flex;
  width: 100%;
  height: 10px;
  overflow: hidden;
  border-radius: var(--radius-pill);
  background: var(--color-border-default);
}

.distribution-segment {
  display: block;
  height: 100%;
}

/* Subtle separator between segments so adjacent same-tone-ish colors
   (yellow → red on heavy-mixed pages) don't blur into each other. */
.distribution-segment + .distribution-segment {
  box-shadow: -1px 0 0 0 rgba(255, 255, 255, 0.7);
}

/* ─── Legend (dots) ───────────────────────────────────────────────── */
.distribution-legend {
  display: flex;
  gap: var(--space-3);
  margin-top: var(--space-2);
  color: var(--color-text-muted);
  font-size: var(--fs-caption);
  line-height: 1.35;
}

.legend-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  white-space: nowrap;
}

.legend-dot {
  display: inline-block;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex: 0 0 auto;
}

/* Optional descriptive sentence (sentimentPattern) shown only when caller
   passes one — most flows omit it now that the hero strip already states
   the verdict. */
.sentiment-text {
  font-size: var(--fs-body);
  color: var(--color-text-secondary);
  margin: var(--space-3) 0 0;
  line-height: 1.5;
}
</style>
