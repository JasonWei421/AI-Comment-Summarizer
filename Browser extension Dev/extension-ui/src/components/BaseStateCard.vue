<template>
  <section class="state-card">
    <div class="state-icon" :class="iconTone" aria-hidden="true">
      <slot name="icon" />
    </div>

    <h2 class="state-title">{{ title }}</h2>

    <p class="state-description">
      {{ description }}
    </p>

    <div v-if="tips.length" class="state-tips">
      <p class="tips-title">Try this:</p>
      <ul>
        <li v-for="(tip, index) in tips" :key="index">{{ tip }}</li>
      </ul>
    </div>

    <div class="state-actions">
      <slot name="actions" />
    </div>

    <p v-if="disabledHint" class="disabled-hint">
      {{ disabledHint }}
    </p>
  </section>
</template>

<script setup>
defineProps({
  title: {
    type: String,
    required: true
  },
  description: {
    type: String,
    required: true
  },
  tips: {
    type: Array,
    default: () => []
  },
  iconTone: {
    type: String,
    default: "info"
  },
  disabledHint: {
    type: String,
    default: ""
  }
})
</script>

<style scoped>
.state-card {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-4);
  width: 100%;
  height: 100%;
  padding: var(--space-4) 10px 10px;
  box-sizing: border-box;
  text-align: center;
}

.state-icon {
  width: 52px;
  height: 52px;
  margin: 0 auto 2px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
}

/* Two semantic icon tones used by the four state cards:
   - info: neutral notice (Initial / NoComments)
   - danger: error / cancellation (Error / Cancelled)
   Both pull from semantic tokens so a future redesign that retunes
   "info blue" or "danger red" propagates here without edits. */
.state-icon.info {
  background: var(--color-state-info-bg);
  color: var(--color-state-info-text);
}

.state-icon.danger {
  background: var(--color-danger-soft);
  color: var(--color-danger);
}

.state-icon :deep(svg) {
  width: 26px;
  height: 26px;
}

.state-title {
  margin: 0;
  font-size: 18px;
  font-weight: var(--fw-bold);
  color: var(--color-text-primary);
  line-height: 1.3;
  letter-spacing: -0.01em;
}

.state-description {
  margin: 0;
  font-size: var(--fs-title);
  line-height: 1.6;
  color: var(--color-text-secondary);
  max-width: 320px;
}

.state-tips {
  width: 100%;
  box-sizing: border-box;
  margin-top: var(--space-1);
  padding: var(--space-3) 14px var(--space-3);
  background: var(--color-bg-card);
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-md);
  text-align: left;
}

.tips-title {
  margin: 0 0 var(--space-2);
  font-size: var(--fs-body);
  font-weight: var(--fw-bold);
  color: var(--color-text-primary);
}

.state-tips ul {
  margin: 0;
  padding-left: 18px;
  color: var(--color-text-secondary);
}

.state-tips li {
  margin-bottom: 6px;
  font-size: var(--fs-body);
  line-height: 1.5;
}

.state-tips li:last-child {
  margin-bottom: 0;
}

.state-actions {
  display: flex;
  gap: 10px;
  width: 100%;
}

/* ─── Slotted button base ────────────────────────────────────────────
   Both layout (height/radius/font) AND color (.btn-primary/.btn-secondary)
   are now defined here, so all consumer state cards (Error / NoComments /
   future ones) get visually identical primary and secondary buttons.
   Previously each consumer scoped its own .btn-primary, which let
   NoCommentsState drift to a lighter blue (#60a5fa) than ErrorState
   (#2563eb) — a real bug, fixed by hoisting. */
.state-actions :deep(button) {
  flex: 1;
  height: 42px;
  border: none;
  border-radius: var(--radius-sm);
  font-size: var(--fs-title);
  font-weight: var(--fw-bold);
  cursor: pointer;
  transition:
    transform 0.15s ease,
    background 0.2s ease,
    box-shadow 0.15s ease,
    opacity 0.15s ease;
}

.state-actions :deep(button:hover) {
  transform: translateY(-1px);
}

.state-actions :deep(button:active) {
  transform: translateY(0);
}

.state-actions :deep(button:disabled) {
  opacity: 0.55;
  cursor: not-allowed;
  transform: none;
  box-shadow: none;
}

.state-actions :deep(.btn-primary) {
  background: var(--color-brand);
  color: #ffffff;
}

.state-actions :deep(.btn-primary:hover:not(:disabled)) {
  background: var(--color-brand-hover);
}

.state-actions :deep(.btn-secondary) {
  background: var(--color-border-default);
  color: var(--color-text-primary);
}

.state-actions :deep(.btn-secondary:hover:not(:disabled)) {
  background: var(--color-border-strong);
}

.disabled-hint {
  margin: 0;
  font-size: var(--fs-body-sm);
  color: var(--color-text-muted);
  line-height: 1.4;
}
</style>
