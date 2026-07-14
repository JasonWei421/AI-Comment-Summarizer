<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'

const props = defineProps({
  behavior: {
    type: Object,
    default: () => null
  }
})

const isProfileExpanded = ref(false)
const isProfileOverflowing = ref(false)
const profileSummaryRef = ref(null)
const showBehaviorScores = ref(false)
// Engagement / platform notes are now plain accordions — click the row
// header to reveal the full text. We dropped the 2-line clamp + per-row
// "More" button (and the overflow measurement that powered them) because
// the screenshot showed three competing "More" links in one card; a
// single chevron-driven pattern keeps the interaction model consistent.
const expandedNotes = ref({})

const measureProfileOverflow = async () => {
  await nextTick()

  const el = profileSummaryRef.value
  if (!el || isProfileExpanded.value) return

  isProfileOverflowing.value = el.scrollHeight > el.clientHeight + 1
}

const toggleNote = (key) => {
  expandedNotes.value = {
    ...expandedNotes.value,
    [key]: !expandedNotes.value[key]
  }
}

const metricRows = computed(() => {
  const labels = Array.isArray(props.behavior?.labels) ? props.behavior.labels : []
  const scores = Array.isArray(props.behavior?.scores) ? props.behavior.scores : []

  return labels.slice(0, 5).map((label, index) => {
    const value = Number(scores[index])
    const score = Number.isFinite(value) ? Math.max(0, Math.min(100, Math.round(value))) : 0

    return {
      label,
      score,
      level: score >= 75 ? 'High' : score >= 45 ? 'Medium' : 'Low',
      tone: score >= 75 ? 'high' : score >= 45 ? 'medium' : 'low'
    }
  })
})

const audienceSegments = computed(() => {
  const segments = Array.isArray(props.behavior?.audienceSegments)
    ? props.behavior.audienceSegments
    : []

  return segments.filter(Boolean).slice(0, 4)
})

const snapshotText = computed(() => {
  const audience = props.behavior?.audienceOrientationLabel || 'This audience'
  const style = props.behavior?.discussionStyleLabel
    ? props.behavior.discussionStyleLabel.toLowerCase()
    : 'general'
  const constructiveness = props.behavior?.constructivenessLabel
    ? props.behavior.constructivenessLabel.toLowerCase()
    : 'mixed'
  const relevance = props.behavior?.temporalRelevanceLabel
    ? ` and ${props.behavior.temporalRelevanceLabel.toLowerCase()} signals`
    : ''

  return `${audience} are giving ${style} feedback with ${constructiveness} discussion quality${relevance}.`
})

// Trait rows in display order. Audience comes first because the inline
// segment list (Homeowners · DIY Enthusiasts · …) hangs off it — keeping
// orientation + segments adjacent prevents the "Audience appears twice"
// confusion that the previous chips-then-segments layout caused.
const traitRows = computed(() => [
  { key: 'audience', label: 'Audience', value: props.behavior?.audienceOrientationLabel },
  { key: 'style', label: 'Style', value: props.behavior?.discussionStyleLabel },
  { key: 'constructiveness', label: 'Constructiveness', value: props.behavior?.constructivenessLabel },
  { key: 'relevance', label: 'Relevance', value: props.behavior?.temporalRelevanceLabel }
].filter((row) => row.value))

watch(
  () => props.behavior?.profileSummary,
  async () => {
    isProfileExpanded.value = false
    await measureProfileOverflow()
  },
  { immediate: true }
)

// Reset compact-note expanded state on every new analysis so the popup
// doesn't carry over the previous run's open accordion.
watch(
  () => [props.behavior?.engagementPattern, props.behavior?.platformNotes],
  () => {
    expandedNotes.value = {}
  },
  { immediate: true }
)

const handleResize = () => {
  void measureProfileOverflow()
}

onMounted(() => {
  measureProfileOverflow()
  window.addEventListener('resize', handleResize)
})

onUnmounted(() => {
  window.removeEventListener('resize', handleResize)
})

// Section-level collapse on top of the HEAD compact-display design.
// Default collapsed so the popup opens compact; users expand the chevron
// when they want to read the rich audience snapshot / metrics.
const expandedSections = ref({
  audienceProfile: false
})

const toggleSection = (sectionName) => {
  const next = !expandedSections.value[sectionName]
  expandedSections.value[sectionName] = next
  // The .profile-summary node only mounts when audienceProfile is open, so
  // the onMounted / watch measurements run while ref is null and leave
  // isProfileOverflowing stuck at false. Re-measure each time we open the
  // section so the "More" toggle correctly reflects the current text.
  if (sectionName === 'audienceProfile' && next) {
    void measureProfileOverflow()
  }
}
</script>

<template>
  <div class="deep-insight-section">
    <section v-if="behavior" class="card audience-section">
      <button
        type="button"
        class="section-header"
        @click="toggleSection('audienceProfile')"
      >
        <h3>Audience Profile</h3>
        <span class="section-arrow">
          {{ expandedSections.audienceProfile ? '▲' : '▼' }}
        </span>
      </button>

      <div v-if="expandedSections.audienceProfile" class="section-body">
        <div class="audience-snapshot">
          <p>{{ snapshotText }}</p>
        </div>

        <dl
          v-if="traitRows.length"
          class="trait-grid"
        >
          <div
            v-for="row in traitRows"
            :key="row.key"
            class="trait-row"
          >
            <dt>{{ row.label }}</dt>
            <dd>
              <span class="trait-value">{{ row.value }}</span>
              <span
                v-if="row.key === 'audience' && audienceSegments.length"
                class="trait-segments"
              >{{ audienceSegments.join(' · ') }}</span>
            </dd>
          </div>
        </dl>

        <div class="profile-summary-block">
          <p
            ref="profileSummaryRef"
            class="profile-summary"
            :class="{ expanded: isProfileExpanded }"
          >
            {{ behavior.profileSummary }}
          </p>
          <button
            v-if="isProfileOverflowing"
            type="button"
            class="summary-toggle"
            @click="isProfileExpanded = !isProfileExpanded"
          >
            {{ isProfileExpanded ? 'Less' : 'More' }}
          </button>
        </div>

        <div
          v-if="metricRows.length"
          class="accordion-row"
        >
          <button
            type="button"
            class="accordion-toggle"
            :aria-expanded="showBehaviorScores"
            @click="showBehaviorScores = !showBehaviorScores"
          >
            <span class="accordion-label">Behavior scores</span>
            <span class="accordion-chevron" aria-hidden="true">
              {{ showBehaviorScores ? '▲' : '▼' }}
            </span>
          </button>

          <div
            v-if="showBehaviorScores"
            class="metric-list"
            aria-label="Audience behavior scores"
          >
            <div
              v-for="metric in metricRows"
              :key="metric.label"
              class="metric-row"
            >
              <div class="metric-topline">
                <span>{{ metric.label }}</span>
                <strong>{{ metric.level }}</strong>
              </div>
              <div class="metric-track">
                <span
                  class="metric-fill"
                  :class="`metric-${metric.tone}`"
                  :style="{ width: `${metric.score}%` }"
                />
              </div>
            </div>
          </div>
        </div>

        <div
          v-if="behavior.engagementPattern"
          class="accordion-row"
        >
          <button
            type="button"
            class="accordion-toggle"
            :aria-expanded="!!expandedNotes.engagement"
            @click="toggleNote('engagement')"
          >
            <span class="accordion-label">Engagement</span>
            <span class="accordion-chevron" aria-hidden="true">
              {{ expandedNotes.engagement ? '▲' : '▼' }}
            </span>
          </button>
          <p
            v-if="expandedNotes.engagement"
            class="accordion-body"
          >
            {{ behavior.engagementPattern }}
          </p>
        </div>

        <div
          v-if="behavior.platformNotes"
          class="accordion-row"
        >
          <button
            type="button"
            class="accordion-toggle"
            :aria-expanded="!!expandedNotes.platform"
            @click="toggleNote('platform')"
          >
            <span class="accordion-label">Platform</span>
            <span class="accordion-chevron" aria-hidden="true">
              {{ expandedNotes.platform ? '▲' : '▼' }}
            </span>
          </button>
          <p
            v-if="expandedNotes.platform"
            class="accordion-body"
          >
            {{ behavior.platformNotes }}
          </p>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped>
.card {
  background: var(--color-bg-card);
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-md);
  padding: var(--space-3);
  margin-bottom: var(--space-3);
  box-shadow: var(--shadow-card);
}

h3 {
  font-size: var(--fs-title);
  font-weight: var(--fw-bold);
  margin: 0 0 var(--space-2) 0;
  color: var(--color-text-primary);
  letter-spacing: -0.01em;
}

/* Section-level collapse header / body — added on top of the HEAD compact
   design so the whole Audience Profile card can be folded in one click. */
.section-header {
  width: 100%;
  border: none;
  background: transparent;
  padding: 0;
  display: flex;
  justify-content: space-between;
  align-items: center;
  cursor: pointer;
  text-align: left;
}

.section-header h3 {
  margin-bottom: 0;
}

.section-arrow {
  font-size: var(--fs-caption);
  color: var(--color-text-muted);
  line-height: 1;
  padding-left: var(--space-2);
}

.section-body {
  margin-top: 10px;
}

.profile-summary-block {
  margin: 0 0 var(--space-3);
}

.audience-snapshot {
  margin-bottom: var(--space-3);
  padding: 9px 10px;
  border-radius: var(--radius-md);
  background: var(--color-bg-stripe);
  border: 1px solid var(--color-border-default);
}

.audience-snapshot p {
  margin: 0;
  color: var(--color-text-primary);
  font-size: var(--fs-body-sm);
  font-weight: var(--fw-bold);
  line-height: 1.45;
}

/* Trait grid: flat label / value rows replacing the old "Label: Value"
   pill chips. Two-column grid with a fixed-ish label gutter so the values
   line up across rows; previously each trait sat in its own pill which
   made the values look like clickable links and forced the eye to scan
   pill-to-pill instead of down a column. The Audience row reuses its
   right-hand cell to show the segment list inline (Homeowners · …) so
   "Audience" only appears once in the card. */
.trait-grid {
  display: grid;
  grid-template-columns: minmax(96px, max-content) 1fr;
  column-gap: var(--space-3);
  row-gap: 6px;
  margin: 0 0 var(--space-3);
  padding: 10px 12px;
  border-radius: var(--radius-md);
  background: var(--color-bg-stripe);
  border: 1px solid var(--color-border-default);
}

.trait-row {
  display: contents;
}

.trait-row dt {
  font-size: var(--fs-caption);
  color: var(--color-text-secondary);
  font-weight: var(--fw-medium);
  line-height: 1.4;
}

.trait-row dd {
  margin: 0;
  min-width: 0;
  font-size: var(--fs-body-sm);
  color: var(--color-text-primary);
  font-weight: var(--fw-bold);
  line-height: 1.4;
}

.trait-value {
  display: block;
}

.trait-segments {
  display: block;
  margin-top: 2px;
  font-size: var(--fs-caption);
  font-weight: var(--fw-regular);
  color: var(--color-text-muted);
  line-height: 1.4;
}

.profile-summary {
  margin: 0;
  font-size: var(--fs-body-sm);
  color: var(--color-text-primary);
  line-height: 1.5;
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.profile-summary.expanded {
  display: block;
  overflow: visible;
}

.summary-toggle {
  display: block;
  margin: 4px 0 0 auto;
  padding: 0;
  border: none;
  background: transparent;
  color: var(--color-brand);
  cursor: pointer;
  font-size: var(--fs-caption);
  font-weight: var(--fw-bold);
}

.summary-toggle:hover {
  color: var(--color-brand-hover);
}

/* Unified accordion pattern for Behavior scores + Engagement + Platform.
   The previous design had three competing "More" links (one per row)
   which read as duplicated actions; folding them all into a chevron-
   driven accordion gives the card one consistent expansion idiom. */
.accordion-row {
  margin-top: var(--space-3);
  padding-top: 10px;
  border-top: 1px solid var(--color-border-default);
}

.accordion-toggle {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
  padding: 0;
  border: none;
  background: transparent;
  color: var(--color-text-primary);
  cursor: pointer;
  font-size: var(--fs-body-sm);
  font-weight: var(--fw-bold);
  text-align: left;
}

.accordion-toggle:hover .accordion-chevron {
  color: var(--color-text-primary);
}

.accordion-label {
  flex: 1 1 auto;
  min-width: 0;
}

.accordion-chevron {
  flex: 0 0 auto;
  font-size: var(--fs-caption);
  color: var(--color-text-muted);
  line-height: 1;
  padding-left: var(--space-2);
}

.accordion-body {
  margin: 8px 0 0;
  font-size: var(--fs-caption);
  color: var(--color-text-secondary);
  line-height: 1.5;
}

.metric-list {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px var(--space-3);
  padding-top: 10px;
}

.metric-row {
  min-width: 0;
}

.metric-topline {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-2);
  margin-bottom: 5px;
  font-size: var(--fs-caption);
  color: var(--color-text-secondary);
}

.metric-topline span {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.metric-topline strong {
  color: var(--color-text-primary);
  font-size: var(--fs-caption);
}

.metric-track {
  height: 7px;
  overflow: hidden;
  border-radius: var(--radius-pill);
  background: var(--color-border-default);
}

.metric-fill {
  display: block;
  height: 100%;
  border-radius: inherit;
}

/* Tier coloring uses the dedicated --color-tier-* tokens so the semantic
   reuse of the green/yellow/red hues from the sentiment palette is
   explicit and centrally controlled. */
.metric-high {
  background: var(--color-tier-high);
}

.metric-medium {
  background: var(--color-tier-medium);
}

.metric-low {
  background: var(--color-tier-low);
}

</style>