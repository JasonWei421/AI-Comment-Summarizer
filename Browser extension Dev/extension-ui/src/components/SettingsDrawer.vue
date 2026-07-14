<script setup>
// Full-cover slide-in panel that hosts the popup's preferences. Today
// it owns auto-start preferences only; new settings (theme, default
// mode, debug toggles) plug in here without re-cluttering the idle
// popup footer.
//
// State + persistence live in App.vue (single source of truth for
// chrome.storage.sync listeners). This component is deliberately
// dumb: it receives the current values + an adapted-platform list,
// emits intent events, and renders.
import { computed, onMounted, onUnmounted } from "vue"

const props = defineProps({
  // True iff the drawer should currently be visible. Parent owns the
  // boolean so a single ESC handler / outside click can dismiss it.
  open: { type: Boolean, default: false },
  // Catch-all generic detector — opt-in, defaults off.
  genericAutoStart: { type: Boolean, default: false },
  // Map of platform.key → enabled (default = on for adapted platforms).
  platformAutoStart: { type: Object, default: () => ({}) },
  // Read-only list of adapted platforms. Parent passes this through
  // so the drawer doesn't reach back into the constants module.
  adaptedPlatforms: { type: Array, default: () => [] }
})

const emit = defineEmits([
  "close",
  "toggle-generic",
  "toggle-platform",
  "toggle-master"
])

// Drawer shows the per-platform list always-expanded — vertical
// real-estate isn't scarce the way it was in the old footer card,
// and the "Enable all" / "Disable all" text link in the section
// header replaces the previous master-switch + chevron combo.

const enabledAdaptedPlatformCount = computed(() =>
  props.adaptedPlatforms.reduce(
    (count, p) => count + (props.platformAutoStart[p.key] ? 1 : 0),
    0
  )
)

const allPlatformsOn = computed(
  () =>
    props.adaptedPlatforms.length > 0 &&
    enabledAdaptedPlatformCount.value === props.adaptedPlatforms.length
)

const platformsMasterIsMixed = computed(() => {
  const n = enabledAdaptedPlatformCount.value
  return n > 0 && n < props.adaptedPlatforms.length
})

const onMasterClick = (event) => {
  // The master <label> sits inside the clickable subheader row. We stop
  // propagation here so flipping the master switch doesn't ALSO toggle
  // the platform-list expansion state. (The template adds @click.stop
  // on the label too — both layers documented for future maintainers.)
  event?.stopPropagation?.()
  emit("toggle-master")
}

// ESC-to-close is a popup convention. The handler lives on window
// because the popup IS effectively a small window — `keydown` events
// fire here regardless of focus location, so we don't need to manage
// focus traps inside the drawer to make the shortcut work.
const onKeyDown = (event) => {
  if (event.key === "Escape" && props.open) {
    emit("close")
  }
}

onMounted(() => {
  window.addEventListener("keydown", onKeyDown)
})
onUnmounted(() => {
  window.removeEventListener("keydown", onKeyDown)
})
</script>

<template>
  <transition name="settings-drawer">
    <div
      v-if="open"
      class="settings-overlay"
      role="dialog"
      aria-modal="true"
      aria-labelledby="settings-drawer-title"
    >
      <header class="settings-header">
        <button
          type="button"
          class="settings-back"
          aria-label="Close settings"
          @click="emit('close')"
        >
          <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
            <path
              d="M10 3 L4 8 L10 13"
              fill="none"
              stroke="currentColor"
              stroke-width="1.8"
              stroke-linecap="round"
              stroke-linejoin="round"
            />
          </svg>
        </button>
        <h2 id="settings-drawer-title" class="settings-title">Settings</h2>
      </header>

      <div class="settings-body">
        <!-- Auto-start preferences. The only category today; future
             settings stack as additional <section> blocks here. -->
        <section class="settings-section">
          <header class="settings-section-header">
            <h3 class="settings-section-title">Auto-start analysis</h3>
            <p class="settings-section-sub">Run on supported pages.</p>
          </header>

          <!-- General toggle in its own card so the catch-all
               detector reads as distinct from the adapted-platform
               list below it. -->
          <div class="settings-group-label">General</div>
          <div class="settings-card">
            <div class="settings-row">
              <span class="settings-row-icon settings-row-icon-generic" aria-hidden="true">
                <svg viewBox="0 0 16 16" width="14" height="14">
                  <circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" stroke-width="1.5" />
                  <path d="M2 8h12 M8 2c2 2 2 10 0 12 M8 2c-2 2 -2 10 0 12" fill="none" stroke="currentColor" stroke-width="1.2" stroke-linecap="round" />
                </svg>
              </span>
              <div class="settings-row-text">
                <span class="settings-row-title">On any page</span>
                <span class="settings-row-sub">
                  Generic detector — may misfire on loose pages
                </span>
              </div>
              <label class="switch" :class="{ on: genericAutoStart }">
                <input
                  type="checkbox"
                  :checked="genericAutoStart"
                  @change="emit('toggle-generic')"
                />
                <span class="switch-track" aria-hidden="true">
                  <span class="switch-thumb"></span>
                </span>
              </label>
            </div>
          </div>

          <!-- Adapted platforms block.
               Header row: section label · count chip · Enable-all
               text-link replacing the old master switch + chevron
               combo. The link toggles every platform at once;
               showing "Disable all" when everything is on, and
               "Enable all" otherwise (mixed counts as "not all
               on" → click sets them all on). -->
          <div class="settings-subheader">
            <span class="settings-subheader-label">Adapted platforms</span>
            <span
              class="settings-subheader-count"
              :class="{
                'count-all': enabledAdaptedPlatformCount === adaptedPlatforms.length,
                'count-none': enabledAdaptedPlatformCount === 0
              }"
            >
              {{ enabledAdaptedPlatformCount }}/{{ adaptedPlatforms.length }}
            </span>
            <button
              type="button"
              class="settings-master-link"
              @click="onMasterClick"
            >
              {{ allPlatformsOn ? 'Disable all' : 'Enable all' }}
            </button>
          </div>

          <ul class="settings-card settings-platforms">
            <li
              v-for="platform in adaptedPlatforms"
              :key="platform.key"
              class="settings-platforms-item"
            >
              <span
                class="settings-row-icon"
                :style="{ backgroundColor: platform.icon.color }"
                aria-hidden="true"
              >{{ platform.icon.glyph }}</span>
              <span class="settings-platforms-label">{{ platform.label }}</span>
              <label
                class="switch switch-sm"
                :class="{ on: !!platformAutoStart[platform.key] }"
              >
                <input
                  type="checkbox"
                  :checked="!!platformAutoStart[platform.key]"
                  @change="emit('toggle-platform', platform.key)"
                />
                <span class="switch-track" aria-hidden="true">
                  <span class="switch-thumb"></span>
                </span>
              </label>
            </li>
          </ul>
        </section>
      </div>
    </div>
  </transition>
</template>

<style scoped>
/* Full-cover overlay anchored to the popup's .container. The container
   in App.vue is a flex column with overflow auto; setting position:
   absolute with inset:0 here means the drawer stacks above main +
   footer without touching their layout, and the existing popup
   width/height bounds the drawer for free. */
.settings-overlay {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  background: var(--color-bg-page);
  z-index: 30;
}

.settings-header {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  padding: var(--space-3) var(--space-3) var(--space-2);
  border-bottom: 1px solid var(--color-border-default);
  background: var(--color-bg-page);
}

.settings-back {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  padding: 0;
  background: none;
  border: none;
  border-radius: var(--radius-md);
  color: var(--color-text-muted);
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease;
}

.settings-back:hover,
.settings-back:focus-visible {
  background: var(--color-bg-stripe);
  color: var(--color-text-primary);
  outline: none;
}

.settings-title {
  margin: 0;
  font-size: var(--fs-h2, 16px);
  font-weight: var(--fw-bold);
  color: var(--color-text-primary);
}

.settings-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: var(--space-2) 0 var(--space-3);
}

.settings-section {
  margin-bottom: var(--space-3);
}

.settings-section-header {
  padding: var(--space-2) var(--space-3) var(--space-2);
}

.settings-section-title {
  margin: 0 0 4px;
  font-size: var(--fs-body-sm);
  font-weight: var(--fw-bold);
  color: var(--color-text-primary);
  letter-spacing: -0.005em;
}

.settings-section-sub {
  margin: 0;
  font-size: var(--fs-caption);
  color: var(--color-text-muted);
  line-height: 1.45;
}

.settings-group-label {
  padding: 14px var(--space-3) 6px;
  font-size: 10px;
  font-weight: var(--fw-bold);
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--color-text-caption);
}

/* Card chrome wraps each settings group (General · Adapted
   platforms). Keeps the drawer body a clean two-card stack
   instead of a flat striped list. Margin is horizontal so the
   cards inset slightly from the drawer edges. */
.settings-card {
  margin: 0 var(--space-3) var(--space-2);
  background: var(--color-bg-card);
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-md);
  overflow: hidden;
}

.settings-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  transition: background-color 0.15s ease;
}

.settings-row:hover {
  background: var(--color-bg-stripe);
}

.settings-row-text {
  display: flex;
  flex-direction: column;
  gap: 2px;
  flex: 1;
  min-width: 0;
}

.settings-row-title {
  font-size: var(--fs-body-sm);
  font-weight: var(--fw-regular);
  color: var(--color-text-primary);
  line-height: 1.3;
}

.settings-row-sub {
  font-size: var(--fs-caption);
  color: var(--color-text-muted);
  line-height: 1.35;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

/* 24×24 brand-color circle with a single-letter glyph. Used for
   each adapted platform AND a special "globe" variant for the
   generic detector row. The background-color comes from inline
   style (set per platform from platforms.js icon.color); the
   glyph is a child text node. */
.settings-row-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: 0 0 auto;
  width: 24px;
  height: 24px;
  border-radius: 50%;
  color: #ffffff;
  font-size: 12px;
  font-weight: var(--fw-bold);
  letter-spacing: 0;
  user-select: none;
}

/* Generic-detector globe icon — neutral gray rather than a brand
   color, since it isn't tied to one platform. */
.settings-row-icon-generic {
  background: var(--color-bg-stripe);
  color: var(--color-text-muted);
  border: 1px solid var(--color-border-default);
}

/* Section header for "Adapted platforms" — label · count · master
   text-link. No longer a button-row (the master toggle has moved
   into the link), so this is just a styled flex container. */
.settings-subheader {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  padding: 10px var(--space-3) 6px;
}

.settings-subheader-label {
  flex: 1;
  font-size: 10px;
  font-weight: var(--fw-bold);
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--color-text-caption);
}

.settings-subheader-count {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  padding: 1px 6px;
  border-radius: var(--radius-pill);
  background: var(--color-state-neutral-bg);
  color: var(--color-state-neutral-text);
  font-size: 10px;
  font-weight: var(--fw-bold);
  font-variant-numeric: tabular-nums;
  letter-spacing: 0.02em;
  white-space: nowrap;
  transition: background-color 0.15s ease, color 0.15s ease;
}

.settings-subheader-count.count-all {
  background: var(--color-brand-soft);
  color: var(--color-state-info-text);
}

.settings-subheader-count.count-none {
  background: var(--color-danger-soft);
  color: var(--color-danger);
}

/* "Enable all" / "Disable all" link replacing the old master
   switch + chevron pair. Reads as a low-weight text action so it
   doesn't compete with the per-platform toggles below. */
.settings-master-link {
  flex: 0 0 auto;
  background: none;
  border: none;
  padding: 2px 4px;
  margin: 0;
  color: var(--color-brand);
  font-size: var(--fs-caption);
  font-weight: var(--fw-medium);
  cursor: pointer;
  border-radius: var(--radius-sm);
  transition: background-color 0.15s ease, color 0.15s ease;
}

.settings-master-link:hover {
  background: var(--color-brand-soft);
}

.settings-master-link:focus-visible {
  outline: 2px solid var(--color-brand);
  outline-offset: 2px;
}

/* Adapted-platforms list. Items use the same icon + label + switch
   pattern as the General row above; visual differentiation comes
   from the brand-color icon disc on the left of each row. */
.settings-platforms {
  list-style: none;
  margin: 0 var(--space-3) var(--space-2);
  padding: 0;
}

.settings-platforms-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 12px;
  transition: background-color 0.15s ease;
}

.settings-platforms-item:hover {
  background: var(--color-bg-stripe);
}

.settings-platforms-item + .settings-platforms-item {
  border-top: 1px solid var(--color-border-default);
}

.settings-platforms-label {
  flex: 1;
  font-size: var(--fs-body-sm);
  color: var(--color-text-primary);
  letter-spacing: -0.005em;
}

/* Slide-in/out for the whole overlay. Uses transform so the GPU
   handles it without layout thrash; backdrop fades alongside. */
.settings-drawer-enter-active,
.settings-drawer-leave-active {
  transition: transform 0.22s ease, opacity 0.22s ease;
}

.settings-drawer-enter-from,
.settings-drawer-leave-to {
  transform: translateX(8px);
  opacity: 0;
}

@media (prefers-reduced-motion: reduce) {
  .settings-drawer-enter-active,
  .settings-drawer-leave-active,
  .switch-track,
  .switch-thumb {
    transition: none;
  }
}

/* ─── iOS-style toggle switch (scoped duplicate of App.vue's) ─────────
   The canonical .switch / .switch-sm styling lives in App.vue's scoped
   <style>; scoped CSS doesn't bleed into child components, so we
   mirror the same selectors and dimensions here. Keep these in sync
   with App.vue if the parent's switch design ever changes.
   ──────────────────────────────────────────────────────────────────── */
.switch {
  position: relative;
  display: inline-flex;
  flex: 0 0 auto;
  width: 32px;
  height: 18px;
  cursor: pointer;
  user-select: none;
  -webkit-tap-highlight-color: transparent;
}

.switch input {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  margin: 0;
  opacity: 0;
  cursor: pointer;
}

.switch-track {
  flex: 1;
  display: block;
  position: relative;
  background: var(--color-border-strong);
  border-radius: var(--radius-pill);
  transition: background-color 0.2s ease;
}

.switch-thumb {
  position: absolute;
  top: 2px;
  left: 2px;
  width: 14px;
  height: 14px;
  background: #ffffff;
  border-radius: 50%;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.18), 0 1px 3px rgba(0, 0, 0, 0.08);
  transition: transform 0.2s cubic-bezier(0.4, 0.0, 0.2, 1),
              box-shadow 0.2s ease;
}

.switch.on .switch-track {
  background: var(--color-brand);
}

.switch.on .switch-thumb {
  transform: translateX(14px);
}

.switch.mixed .switch-track {
  background: linear-gradient(
    to right,
    var(--color-brand) 0%,
    var(--color-brand) 50%,
    var(--color-border-strong) 50%,
    var(--color-border-strong) 100%
  );
}

.switch.mixed .switch-thumb {
  transform: translateX(7px);
}

.switch-sm.mixed .switch-thumb {
  transform: translateX(6px);
}

.switch:hover .switch-track {
  background: #b8c0cc;
}

.switch.on:hover .switch-track {
  background: var(--color-brand-hover);
}

.switch:focus-within .switch-track {
  box-shadow: 0 0 0 3px rgba(37, 99, 235, 0.22);
}

.switch:active .switch-thumb {
  width: 16px;
}

.switch-sm {
  width: 28px;
  height: 16px;
}

.switch-sm .switch-thumb {
  width: 12px;
  height: 12px;
}

.switch-sm.on .switch-thumb {
  transform: translateX(12px);
}

.switch-sm:active .switch-thumb {
  width: 14px;
}
</style>
