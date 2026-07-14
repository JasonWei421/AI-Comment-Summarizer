<template>
  <BaseStateCard
    class="initial-card"
    title="Ready to analyze"
    description="Click the button below to start analysis of this page."
    :tips="tips"
    icon-tone="info"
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
        <path d="M12 2v4" />
        <path d="M12 18v4" />
        <path d="M4.93 4.93l2.83 2.83" />
        <path d="M16.24 16.24l2.83 2.83" />
        <path d="M2 12h4" />
        <path d="M18 12h4" />
        <path d="M4.93 19.07l2.83-2.83" />
        <path d="M16.24 7.76l2.83-2.83" />
      </svg>
    </template>
  </BaseStateCard>
</template>

<script setup>
import BaseStateCard from './BaseStateCard.vue'

const tips = [
  "Basic Analysis gives a quick summary of the visible comments",
  "Run Deep Comment Analysis afterwards for broader coverage"
]
</script>

<style scoped>
.initial-card {
  padding-top: 22px;
}

.initial-card :deep(.state-icon) {
  width: 44px;
  height: 44px;
  margin-bottom: 0;
}

.initial-card :deep(.state-icon svg) {
  width: 24px;
  height: 24px;
}

.initial-card :deep(.state-title) {
  font-size: 17px;
}

.initial-card :deep(.state-description) {
  max-width: 330px;
}

.initial-card :deep(.state-tips) {
  margin-top: 0;
  padding: 12px 14px;
}

.initial-card :deep(.state-tips li) {
  margin-bottom: 5px;
}
</style>
