<template>
  <BaseStateCard
    :title="title"
    :description="description"
    :tips="tips"
    :icon-tone="iconTone"
    :disabled-hint="deepDisabled && deepDisabledReason ? deepDisabledReason : ''"
  >
    <template #icon>
      <!--
        Two icon variants:
        - "info" circle (lower-case `i`) for soft tips — used when the
          page genuinely isn't analyzable and there's nothing the user
          can usefully retry (NETWORK_ERROR, INVALID_PAGE).
        - "alert" circle (exclamation) for true failures the user
          can take action on (ANALYSIS_FAILED — retry / reload / etc.).
      -->
      <svg
        v-if="iconTone === 'info'"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="1.8"
        stroke-linecap="round"
        stroke-linejoin="round"
      >
        <circle cx="12" cy="12" r="9" />
        <path d="M12 8h.01" />
        <path d="M11 12h1v5h1" />
      </svg>
      <svg
        v-else
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="1.8"
        stroke-linecap="round"
        stroke-linejoin="round"
      >
        <circle cx="12" cy="12" r="9" />
        <path d="M12 8v5" />
        <path d="M12 16h.01" />
      </svg>
    </template>

    <template #actions>
      <button
        v-if="showRetry"
        class="btn-secondary"
        @click="$emit('retry-basic')"
      >
        Retry Basic Analysis
      </button>

      <button
        v-if="showDeep"
        class="btn-primary"
        :disabled="deepDisabled"
        :title="deepDisabled ? deepDisabledReason : ''"
        @click="$emit('deep-analysis')"
      >
        Deep Comment Analysis
      </button>

      <button
        v-if="showDismiss"
        class="btn-secondary"
        @click="$emit('clear')"
      >
        Back
      </button>
    </template>
  </BaseStateCard>
</template>

<script setup>
import { computed } from 'vue'
import BaseStateCard from './BaseStateCard.vue'

const props = defineProps({
  errorCode: {
    type: String,
    default: ""
  },
  errorMsg: {
    type: String,
    default: ""
  },
  deepDisabled: {
    type: Boolean,
    default: false
  },
  deepDisabledReason: {
    type: String,
    default: ""
  }
})

defineEmits(['retry-basic', 'deep-analysis', 'clear'])

// NETWORK_ERROR and INVALID_PAGE both mean "this page just isn't
// analyzable right now" — there's nothing wrong from the user's
// perspective, so the surface reads as an informational tip
// (soft blue) rather than a destructive failure (red).
const isSoftTip = computed(() =>
  props.errorCode === "NETWORK_ERROR" || props.errorCode === "INVALID_PAGE"
)

const iconTone = computed(() => (isSoftTip.value ? "info" : "danger"))

const title = computed(() => {
  if (props.errorCode === "INVALID_PAGE") {
    return "This page cannot be analyzed"
  }

  if (props.errorCode === "NETWORK_ERROR") {
    return "This page isn't analyzable right now"
  }

  if (props.errorCode === "ANALYSIS_FAILED") {
    return "Analysis failed"
  }

  return "Something went wrong"
})

const description = computed(() => {
  if (props.errorCode === "INVALID_PAGE") {
    return "Internal browser pages and extension pages are not supported."
  }

  if (props.errorCode === "NETWORK_ERROR") {
    return (
      props.errorMsg ||
      "Either the backend service is unavailable, or this page doesn't expose analyzable comments."
    )
  }

  if (props.errorCode === "ANALYSIS_FAILED") {
    return props.errorMsg || "An unexpected error occurred during analysis."
  }

  return props.errorMsg || "An unexpected error occurred."
})

const tips = computed(() => {
  if (props.errorCode === "INVALID_PAGE") {
    return [
      "Open a normal webpage instead of a browser internal page",
      "Then try Basic Analysis or Deep Comment Analysis again"
    ]
  }

  if (props.errorCode === "NETWORK_ERROR") {
    return [
      "Try a page with visible comments — YouTube, Reddit, Amazon, Booking, etc.",
      "If the page should support analysis, check that the backend service is running"
    ]
  }

  if (props.errorCode === "ANALYSIS_FAILED") {
    return [
      "Try Basic Analysis again",
      "If the issue continues, refresh the page and retry"
    ]
  }

  return []
})

// Retry / Deep only make sense when the failure is something the user
// can plausibly fix by trying again on the same page. For soft-tip
// states (page-not-analyzable, network unreachable) retry on the
// same conditions would just reproduce the same error, so we hide
// those buttons and show a Back/Dismiss action instead.
const showRetry = computed(() => !isSoftTip.value)
const showDeep = computed(() => !isSoftTip.value)
const showDismiss = computed(() => isSoftTip.value)
</script>

<!--
  No <style> block here intentionally. .btn-primary / .btn-secondary used by
  this state's slotted buttons are styled by BaseStateCard via :deep() so all
  state cards (Error / NoComments / future) share an identical button look.
  Previously each consumer redeclared the styles and drifted in color.
-->

