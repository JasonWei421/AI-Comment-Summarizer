<template>
  <BaseStateCard
    class="cancelled-card"
    title="Analysis was cancelled"
    description="The current analysis task was stopped. You can start a new analysis whenever you are ready."
    :tips="tips"
    icon-tone="danger"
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
        <circle cx="12" cy="12" r="9" />
        <path d="M12 7v6" />
        <path d="M12 16.5h.01" />
      </svg>
    </template>

  </BaseStateCard>
</template>

<script setup>
import BaseStateCard from './BaseStateCard.vue'

const tips = [
  "Start Basic Analysis again for a quick summary",
  "Run Deep Comment Analysis later if you need broader coverage"
]
</script>

<style scoped>
.cancelled-card {
  padding-top: 22px;
}

.cancelled-card :deep(.state-icon) {
  width: 44px;
  height: 44px;
  margin-bottom: 0;
}

.cancelled-card :deep(.state-icon svg) {
  width: 24px;
  height: 24px;
}

.cancelled-card :deep(.state-title) {
  font-size: 17px;
}

.cancelled-card :deep(.state-description) {
  max-width: 330px;
}

.cancelled-card :deep(.state-tips) {
  margin-top: 0;
  padding: 12px 14px;
}

.cancelled-card :deep(.state-tips li) {
  margin-bottom: 5px;
}
</style>
