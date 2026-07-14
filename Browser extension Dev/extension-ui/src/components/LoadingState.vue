<script setup>
import { computed } from 'vue'

const props = defineProps({
  currentLoadingMsg: {
    type: String,
    default: ""
  },
  currentStep: {
    type: String,
    default: ""
  },
  currentDetail: {
    type: String,
    default: ""
  },
  progressPercent: {
    type: Number,
    default: 0
  },
  loadedCommentCount: {
    type: Number,
    default: 0
  },
  backendCommentCount: {
    type: Number,
    default: 0
  }
})

// Hide the detail line when it just echoes the headline. App.vue's
// deriveLoadingMessage falls back to `detail || step || LOADING_FALLBACK_MSG`
// when no derivation rule matches, so on late-stage states (e.g. the
// "Still waiting for the backend..." 92% case) headline and detail end up
// identical — rendering both was duplicating ~2 wrapped lines and pushing
// content past <main>'s height, which surfaced as a popup scrollbar.
const normalizeForCompare = (value) =>
  String(value || "").trim().toLowerCase()

const hasDistinctDetail = computed(() => {
  const detail = normalizeForCompare(props.currentDetail)
  if (!detail) return false
  const headline = normalizeForCompare(props.currentLoadingMsg)
  if (!headline) return true
  // Treat substring containment in either direction as "same line" — the
  // fallback can also produce a longer derived headline that wraps the
  // raw detail, or vice versa.
  return !(detail.includes(headline) || headline.includes(detail))
})
</script>

<template>
  <div class="loading-state">
    <div class="loader-container">
      <div class="spinner"></div>
      <div class="pulse-ring"></div>
    </div>

    <!-- `title` mirrors the visible text so the browser's native tooltip
         restores the full message when the 2-line clamp truncates it. -->
    <p class="loading-text" :title="currentLoadingMsg">{{ currentLoadingMsg }}</p>
    <p class="loading-subtext">{{ currentStep }}</p>
    <p
      v-if="hasDistinctDetail"
      class="loading-subtext loading-detail"
      :title="currentDetail"
    >{{ currentDetail }}</p>
    <p class="loading-subtext">Progress: {{ progressPercent }}%</p>

    <div class="progress-bar">
      <div class="progress-fill" :style="{ width: progressPercent + '%' }"></div>
    </div>

    <p v-if="loadedCommentCount > 0" class="loading-subtext">
      Comments currently loaded on page: {{ loadedCommentCount }}
    </p>

    <p v-if="backendCommentCount > 0" class="loading-subtext">
      Comments collected for analysis: {{ backendCommentCount }}
    </p>

    <p class="loading-subtext">Estimated time: 30~60s. Please be patient...</p>

    <!-- Replaces a redundant page toast that used to fire from background.js
         the moment the user clicked Analyze. The toast said exactly this:
         "analysis runs in the background, results will appear here next
         time you open the popup". Showing the same hint inline keeps it
         from being clipped behind the popup itself (extension popups dock
         at top-right, where the toast also lived) while still answering
         the question users actually want answered after hitting Analyze:
         "is it safe to close this and come back later?" -->
    <p class="loading-subtext loading-background-hint">
      Analysis runs in the background — you can close this popup and
      reopen it later to see results.
    </p>
  </div>
</template>

<style scoped>
.loading-state {
  /* Fill the available height in <main> and centre vertically so the panel
     looks identical regardless of how long the current step / detail text
     is. Without min-height: 100% short messages would float at the top of
     a half-empty area; without flex centring long messages would push the
     bottom past <main>'s scroll boundary and force a scrollbar. */
  min-height: 100%;
  display: flex;
  flex-direction: column;
  justify-content: center;
  align-items: center;
  text-align: center;
  padding: var(--space-4) var(--space-2);
  font-size: var(--fs-title);
  color: var(--color-text-muted);
  box-sizing: border-box;
}

.loader-container {
  position: relative;
  width: 50px;
  height: 50px;
  margin: 0 auto var(--space-4);
}

.spinner {
  position: absolute;
  top: 0;
  left: 0;
  width: 100%;
  height: 100%;
  border: 4px solid var(--color-border-default);
  border-top: 4px solid var(--color-brand);
  border-radius: 50%;
  animation: spin 1s linear infinite;
  box-sizing: border-box;
}

.pulse-ring {
  position: absolute;
  top: -5px;
  left: -5px;
  width: 60px;
  height: 60px;
  border: 2px solid var(--color-brand);
  border-radius: 50%;
  animation: pulse 2s ease-out infinite;
  opacity: 0;
}

.loading-text {
  font-weight: var(--fw-bold);
  color: var(--color-text-primary);
  margin: 0 0 var(--space-1);
  max-width: 92%;
  /* Cap the headline so different stage messages occupy the same vertical
     budget. "The language model is analyzing themes, sentiment..." would
     wrap to 3 lines without this and shove the rest of the panel down. */
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.loading-subtext {
  font-size: var(--fs-body-sm);
  color: var(--color-text-caption);
  margin: 2px 0;
  max-width: 92%;
}

.loading-detail {
  /* `currentDetail` is the longest, most variable string in the panel.
     Clamp it the same way as the headline so the overall height stops
     drifting between stages. */
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.progress-bar {
  width: 100%;
  height: 8px;
  background: var(--color-border-default);
  border-radius: var(--radius-pill);
  overflow: hidden;
  margin: var(--space-2) 0 10px;
}

.progress-fill {
  height: 100%;
  background: var(--color-brand);
  transition: width 0.3s ease;
}

.loading-background-hint {
  /* Visually distinct from the progress text above so users read it as a
     hint rather than yet another status line. Soft blue tint matches the
     primary brand colour without competing with the spinner. */
  margin-top: 14px;
  padding: var(--space-2) var(--space-3);
  background: var(--color-state-info-bg);
  color: var(--color-state-info-text);
  border-radius: var(--radius-md);
  font-size: var(--fs-body-sm);
  line-height: 1.45;
  max-width: 92%;
}

@keyframes spin {
  0% { transform: rotate(0deg); }
  100% { transform: rotate(360deg); }
}

@keyframes pulse {
  0% { transform: scale(0.8); opacity: 0.8; }
  100% { transform: scale(1.3); opacity: 0; }
}
</style>