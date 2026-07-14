<script setup>
import { computed, ref } from 'vue'

const props = defineProps({
  comments: {
    type: Array,
    default: () => []
  },
  expandedComments: {
    type: Object,
    default: () => ({})
  },
  overflowingComments: {
    type: Object,
    default: () => ({})
  }
})

const emit = defineEmits(['toggle-comment', 'section-expanded'])

// Section-level collapse — default collapsed so the popup opens compact;
// users expand via the chevron when they want to dig in.
const isExpanded = ref(false)

const toggleSection = () => {
  isExpanded.value = !isExpanded.value
  // The .comment-text DOM nodes only exist while the section is expanded,
  // so the parent's overflow detection (querySelectorAll on `.comment-text`)
  // returns an empty set on the first run when this section is collapsed.
  // Notify on every expand so the parent can re-measure now that the nodes
  // are mounted, otherwise "Show more" never appears for clamped comments.
  if (isExpanded.value) emit('section-expanded')
}

const looksLikeSocialUsernamePrefix = (token, originalText) => {
  const value = String(token || '').trim()
  if (!/^[A-Za-z0-9._]{2,30}$/.test(value)) return false
  if (/^[A-Z]/.test(value)) return false
  if (/^(?:reply|like|view|follow|following|verified)$/i.test(value)) return false

  const escaped = value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const hasProfileMarker = new RegExp(
    `^${escaped}\\s+(?:verified\\s+)?(?:\\d+\\s*)?(?:s|m|h|d|w|mo|y)\\b`,
    'i'
  ).test(String(originalText || '').trim())
  const hasUsernameShape = /[._\d]/.test(value)
  return hasProfileMarker || hasUsernameShape
}

const hotelOwnerResponseMarker = /\b(?:thank you(?:\s+(?:so|very)\s+much)?\s+for\s+(?:your|the)\s+(?:kind\s+)?(?:words|feedback|review|comments?)|we(?:'|’)?re delighted (?:to hear|that you|you|to know)|we are delighted (?:to hear|that you|you|to know)|we(?:'|’)?re thrilled (?:to hear|that you|you|to know)|your feedback means a lot to us|we truly appreciate your feedback|we appreciate your feedback|your comments help us identify areas for improvement|we'?re committed to making your next stay|(?:we\s+)?look forward to welcoming you(?:\s+back)?|regards,\s*[^.]{0,80}\b(?:general manager|hotel manager|front office manager|management)|(?:general manager|hotel manager|front office manager)\b)/i

const stripHotelOwnerResponse = (value = '') => {
  const text = String(value || '').replace(/\s+/g, ' ').trim()
  const match = text.match(hotelOwnerResponseMarker)
  if (!match || match.index == null) return text
  return text
    .slice(0, match.index)
    .replace(/[\s.,;:!?|\-/"'“”‘’]+$/g, '')
    .trim()
}

// Bazaarvoice (BestBuy / Bunnings / HomeDepot / Lowe's …) renders each review
// as one flat block of plain text:
//
//   "[<Location>] Review <N> Votes <N> <rating> out of 5 stars. <Title>
//    <relative-time> <Body>. <Yes|No>, I (do not) recommend this product.
//    <Attribute> of Product, <N> out of 5 …"
//
// When the basic-mode content script (or the DOM fallback in the deep
// scraper) reads this widget as innerText, every one of those segments ends
// up glued onto the comment body. The patterns below peel off the three
// noise bands in order: leading header, title-then-relative-time prefix
// (which BV repeats as the first line of the body), and trailing
// recommend-blurb + per-attribute rating cluster.
const BV_HEADER_RE =
  /^\s*(?:[A-Z][A-Za-z, .'-]{0,80}\s+)?Review\s+\d+\s+Votes?\s+\d+\s+\d+(?:\.\d+)?\s+out\s+of\s+\d+\s+stars\.?\s*/i

// Title (≤150 chars, no sentence-ending period) followed by a relative-time
// phrase, followed by a capital letter that signals the start of the real
// body. The capital-letter lookahead keeps us from chopping legitimate body
// content that just happens to contain "X years ago" mid-sentence.
const BV_TITLE_TIME_RE =
  /^([^.!?\n]{2,150}?)\s+(?:\d+\s+(?:minute|hour|day|week|month|year)s?\s+ago|an?\s+(?:minute|hour|day|week|month|year)\s+ago|yesterday|today|just\s+now)\s+(?=[A-Z“"'])/i

const BV_RECOMMEND_RE =
  /\s*(?:Yes|No),\s*I\s+(?:do\s+not\s+|don'?t\s+)?recommend\s+this\s+product\.?\s*/gi

// Trailing cluster of per-attribute ratings: "Quality of Product, 5.0 out of
// 5 Value of Product, 5.0 out of 5". Each unit is "<Attribute Phrase>, <N>
// out of <N>" and they are concatenated with no separator, so we match one or
// more anchored at the end of the string.
const BV_TRAILING_RATINGS_RE =
  /(?:\s*[A-Z][A-Za-z' /-]{1,60}?,\s*\d+(?:\.\d+)?\s+out\s+of\s+\d+\.?)+\s*$/

const stripBazaarvoiceNoise = (value = '') => {
  let text = String(value || '').replace(/\s+/g, ' ').trim()
  if (!text) return text

  text = text.replace(BV_HEADER_RE, '').trim()
  text = text.replace(BV_TRAILING_RATINGS_RE, '').trim()
  text = text.replace(BV_RECOMMEND_RE, ' ').replace(/\s+/g, ' ').trim()
  // Re-run the trailing cluster — the recommend phrase often sits between
  // the body and the per-attribute ratings, so removing it can expose a
  // second cluster we couldn't reach on the first pass.
  text = text.replace(BV_TRAILING_RATINGS_RE, '').trim()
  text = text.replace(BV_TITLE_TIME_RE, '').trim()

  return text
}

const cleanGoldenCommentText = (value = '') => {
  let text = String(value || '').replace(/\s+/g, ' ').trim()
  if (!text) return text

  text = stripHotelOwnerResponse(text)
  text = stripBazaarvoiceNoise(text)

  // Strip a trailing TikTok-style UI footer only when the tail has an
  // unambiguous UI shape: a numeric likes count, a "view (all N) replies/
  // comments" link, or a bare "view replies" link. The previous version of
  // this regex also matched bare "reply" / "like" / "send" / "share" in
  // alternation with a case-insensitive flag, which silently truncated long
  // comments at the first occurrence of any of those words inside the body
  // (e.g. "how the brain can act like an overactive smoke detector...").
  text = text.replace(
    /\s+(?:\d[\d,]*(?:\.\d+)?\s*[kmb]?\s+likes?\b|view\s+all\s+\d[\d,]*(?:\.\d+)?\s*[kmb]?\s+(?:replies|comments)\b|view\s+replies?\b)[\s\S]*$/i,
    ''
  ).trim()
  text = text.replace(/\s+(?:read more|show more|see more)$/i, '').trim()

  const inferred = text.match(/^([A-Za-z0-9._]{2,30})\s+(?:verified\s+)?(?:(?:\d+\s*)?(?:s|m|h|d|w|mo|y)\s+)?(.+)$/i)
  if (inferred) {
    const possibleAuthor = inferred[1].trim()
    const possibleBody = inferred[2].trim()
    if (
      looksLikeSocialUsernamePrefix(possibleAuthor, text) &&
      possibleBody.length >= 2 &&
      !/^(?:reply|like|view|follow|following)\b/i.test(possibleBody)
    ) {
      text = possibleBody
    }
  }

  text = text.replace(/^(?:verified\s+)?(?:\d+\s*)?(?:s|sec|m|min|h|d|w|mo|mon|y|yr)s?\s+/i, '').trim()

  if (text.length >= 2 && text[0] === text[text.length - 1] && ['"', "'"].includes(text[0])) {
    text = text.slice(1, -1).trim()
  }

  return text
}

const cleanedComments = computed(() => {
  return (props.comments || [])
    .map((comment) => ({
      ...comment,
      text: cleanGoldenCommentText(comment?.text || '')
    }))
    .filter((comment) => comment.text)
})
</script>

<template>
  <section
    v-if="cleanedComments && cleanedComments.length > 0"
    class="card golden-comment-section"
  >
    <button class="section-header" @click="toggleSection">
      <h3>Top Valuable Comments</h3>
      <span class="section-arrow">
        {{ isExpanded ? '▲' : '▼' }}
      </span>
    </button>

    <div v-if="isExpanded" class="section-body">
      <div
        v-for="(comment, index) in cleanedComments"
        :key="index"
        class="comment-box"
      >
        <div
          class="comment-text"
          :class="{ expanded: expandedComments[index] }"
        >
          "{{ comment.text }}"
        </div>

        <div
          v-if="comment.truncatedByPlatform"
          class="truncation-hint"
          title="The platform truncates long comments behind a 'See more' button. Open the comment on the original page or use Deep Comment Analysis for the full text."
        >
          … Truncated by platform — open on the page or use Deep Analysis for the full text.
        </div>

        <button
          v-if="overflowingComments[index]"
          class="toggle-btn"
          @click="emit('toggle-comment', index)"
        >
          {{ expandedComments[index] ? "Show less" : "Show more" }}
        </button>

        <div class="comment-meta">
          <span class="like-badge">Likes: {{ comment.likes }}</span>
          <span class="score-badge">Impact Score: {{ comment.score }}</span>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
/* `.card` here intentionally re-declares the same chrome as App.vue's
   global `.card` rule (the App.vue style is unscoped while this one is
   scoped, so we need a copy). The "golden" variant below adds an amber
   tint on top — the only place sentiment-adjacent yellow is allowed
   outside the SentimentGauge, and only because "top valuable comments"
   is itself a highlight/star concept (warm color = special). */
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

/* Amber tint specifically for the "Top Valuable Comments" treatment.
   Hardcoded shades here are the deliberate accent — abstracting them
   into design tokens would invite reuse, which is exactly what we
   don't want for a one-off highlight. */
.golden-comment-section {
  border-color: #fbbf24;
  background-color: #fffbeb;
}

.golden-comment-section h3 {
  color: #b45309;
}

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
  color: #b45309;
  line-height: 1;
  padding-left: var(--space-2);
}

.section-body {
  margin-top: var(--space-2);
}

.comment-box {
  background: rgba(255, 255, 255, 0.7);
  border-radius: var(--radius-sm);
  padding: 10px;
  margin-bottom: var(--space-2);
  border: 1px solid #fcd34d;
}

.comment-box:last-child {
  margin-bottom: 0;
}

.comment-text {
  font-style: italic;
  color: var(--color-text-secondary);
  margin-bottom: var(--space-2);
  white-space: pre-wrap;
  word-break: break-word;
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.comment-text.expanded {
  display: block;
  -webkit-line-clamp: unset;
  overflow: visible;
}

.toggle-btn {
  display: block;
  margin-top: -2px;
  margin-bottom: var(--space-2);
  margin-left: auto;
  padding: 0;
  border: none;
  background: none;
  color: var(--color-brand);
  font-size: var(--fs-body-sm);
  cursor: pointer;
  font-weight: var(--fw-medium);
  text-align: right;
}

.truncation-hint {
  font-size: var(--fs-caption);
  color: #92400e;
  font-style: italic;
  margin-top: -4px;
  margin-bottom: 6px;
  line-height: 1.35;
  cursor: help;
}

.toggle-btn:hover {
  text-decoration: underline;
}

.comment-meta {
  display: flex;
  gap: var(--space-2);
  font-size: var(--fs-caption);
  font-weight: var(--fw-bold);
}

/* Pill-style badges. Likes use the brand-soft pair (consistent with the
   primary/info chips in App.vue); the "score" badge gets a warm muted
   tone since red-on-pink reads as alarming when these scores are just
   relative ranks, not warnings. */
.like-badge {
  color: var(--color-state-info-text);
  background: var(--color-brand-soft);
  padding: 2px 6px;
  border-radius: var(--radius-sm);
}

.score-badge {
  color: #b45309;
  background: #fef3c7;
  padding: 2px 6px;
  border-radius: var(--radius-sm);
}
</style>
