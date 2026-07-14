<template>
  <BaseStateCard
    :title="title"
    :description="description"
    :tips="tips"
    icon-tone="info"
    :disabled-hint="deepDisabled && deepDisabledReason ? deepDisabledReason : ''"
  >
    <template #icon>
      <svg
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="1.8"
        stroke-linecap="round"
        stroke-linejoin="round"
      >
        <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
        <path d="M8 9h8" />
        <path d="M8 13h5" />
      </svg>
    </template>

    <template #actions>
      <!-- Three action layouts:
           - structurally-non-analyzable: page literally has no comment
             surface (Overleaf, Figma…). Retry won't help; hide buttons.
           - downstream-timeout: cloud Reddit scrape exceeded 180s.
             Retrying *might* help (transient rate-limit) but Deep just
             failed, so show only Retry.
           - default (scroll-to-load): show both Retry + Deep. -->
      <template v-if="isStructurallyNonAnalyzable" />
      <template v-else-if="isDownstreamTimeout">
        <button class="btn-primary" @click="$emit('retry-basic')">
          Try Again
        </button>
      </template>
      <template v-else>
        <button class="btn-secondary" @click="$emit('retry-basic')">
          Retry Basic Analysis
        </button>
        <button
          class="btn-primary"
          :disabled="deepDisabled"
          :title="deepDisabled ? deepDisabledReason : ''"
          @click="$emit('deep-analysis')"
        >
          Deep Comment Analysis
        </button>
      </template>
    </template>
  </BaseStateCard>
</template>

<script setup>
import { computed } from 'vue'
import BaseStateCard from './BaseStateCard.vue'

const props = defineProps({
  // Optional context message from the backend — when the message
  // indicates the page is STRUCTURALLY non-analyzable (e.g. an
  // Overleaf editor surface, a Figma canvas, a Notion document),
  // the popup paints a different tip than the "scroll-to-load"
  // case. Detected via substring matches that mirror the backend
  // messages in main.py.
  reasonMessage: {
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

defineEmits(['retry-basic', 'deep-analysis'])

// "Structurally non-analyzable" cases — any of the three composite-
// gate rejections from utils/page_analyzability.py:
//   - blocked_host    ("document or code editor")
//   - code_fragments  ("looks like source code")
//   - document_text   ("doesn't look like user comments")
// Scrolling won't help in any of them because the page literally
// does not have a user-comment surface.
const isStructurallyNonAnalyzable = computed(() => {
  const msg = props.reasonMessage || ""
  return (
    msg.includes("does not appear to have user comments") ||
    msg.includes("document or code editor") ||
    msg.includes("doesn't look like user comments") ||
    msg.includes("looks like source code")
  )
})

// Cloud Apify router cut the Reddit downstream actor off at its hard
// cap before it returned data. Substrings mirror the message in
// my_actor/fetchers.py:fetch_reddit_comments → ApifyRouterTimeoutError
// → HTTPException detail. Distinct from the structural case because
// retrying may succeed (transient rate-limit) and Deep just failed.
// Match on stable substrings that don't pin a specific second count.
const isDownstreamTimeout = computed(() => {
  const msg = props.reasonMessage || ""
  return (
    msg.includes("Reddit comment scraping exceeded") ||
    msg.includes("very large or Reddit is rate-limiting")
  )
})

const title = computed(() => {
  if (isStructurallyNonAnalyzable.value) return "No comments to analyze on this page"
  if (isDownstreamTimeout.value) return "Reddit thread is too large to scrape in time"
  return "Open the comment section to analyze"
})

const description = computed(() => {
  if (isStructurallyNonAnalyzable.value) {
    return (
      "This page looks like a document/code editor or a tool without " +
      "a user-comment surface. Try a page that has visible reader " +
      "comments or product reviews."
    )
  }
  if (isDownstreamTimeout.value) {
    return (
      "Our cloud scraper hit its time budget before Reddit returned the " +
      "comments. The thread may be very large, or Reddit may be " +
      "rate-limiting us right now."
    )
  }
  return (
    "We couldn't see any comments yet. Scroll to (or expand) the " +
    "comments section on the page, wait a moment for it to load, " +
    "then click Retry below."
  )
})

// Tip lists differ by case. For non-analyzable hosts we suggest
// switching to a supported platform; for "scroll-to-load" we lead
// with the scroll action; for timeout we suggest retry / smaller thread.
const tipsAnalyzable = [
  "Scroll down to the comments / reviews section on the page",
  "Wait a couple of seconds for the comments to render",
  "Then click Retry Basic Analysis below",
  "Refresh the page first if it has been open for a long time",
  "Or use Deep Comment Analysis to let the backend fetch comments directly"
]

const tipsNonAnalyzable = [
  "Try a page with user comments: YouTube, Reddit, X / Twitter, TikTok, Bilibili",
  "Or a product / service review page: Amazon, Booking, Google Maps, BestBuy",
  "Document editors (Overleaf, Notion, Google Docs), canvases (Figma, Miro), and consoles aren't supported"
]

const tipsDownstreamTimeout = [
  "Wait a minute and click Try Again — Reddit rate-limits often clear quickly",
  "Or pick a smaller Reddit thread with fewer top-level comments and replies",
  "Threads with thousands of replies may still be too large to finish in time"
]

const tips = computed(() => {
  if (isStructurallyNonAnalyzable.value) return tipsNonAnalyzable
  if (isDownstreamTimeout.value) return tipsDownstreamTimeout
  return tipsAnalyzable
})
</script>

<!--
  No <style> block here intentionally. Button colors are owned by
  BaseStateCard via :deep() so this card's primary action visually matches
  ErrorState's primary action (previously they drifted: this one used a
  lighter #60a5fa and ErrorState used the brand #2563eb).
-->

