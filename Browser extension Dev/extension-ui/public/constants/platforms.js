// ----------------------------------------------------
// Adapted-platform metadata for the basic-mode auto-start detector.
//
// The content-script (`public/content/commentDetector.js`) inlines its own
// detector list because MV3 content scripts can't easily import ES modules.
// This file exists so the popup UI can render a parallel set of toggles
// without re-declaring the human-readable labels in two places. Keep the
// `key` values here in sync with the `key` values in the detector list.
//
// Storage shape (chrome.storage.sync, key = AUTO_START_PLATFORMS_KEY):
//   { youtube: true, reddit: false, ... }
//
// Missing keys default to `true` — adapted platforms are opt-out (they
// already auto-start by default today, and we don't want to silently
// disable them on upgrade).
// ----------------------------------------------------

export const AUTO_START_PLATFORMS_KEY = "autoStartPlatforms";

// `icon` is consumed by the popup's SettingsDrawer to render a small
// brand-colored circle with a letter glyph next to each platform row.
// We deliberately use letter glyphs rather than real logos to keep the
// extension trademark-safe. Two platforms share the same first letter
// (Bilibili / Booking) — the color difference handles disambiguation.
export const ADAPTED_PLATFORMS = Object.freeze([
  { key: "youtube",         label: "YouTube",             icon: { glyph: "Y", color: "#FF0033" } },
  { key: "reddit",          label: "Reddit",              icon: { glyph: "R", color: "#FF4500" } },
  { key: "bilibili",        label: "Bilibili",            icon: { glyph: "B", color: "#00A1D6" } },
  { key: "google_reviews",  label: "Google Maps reviews", icon: { glyph: "G", color: "#4285F4" } },
  { key: "x",               label: "X / Twitter",         icon: { glyph: "X", color: "#0F1419" } },
  { key: "amazon_reviews",  label: "Amazon reviews",      icon: { glyph: "A", color: "#FF9900" } },
  { key: "booking_reviews", label: "Booking.com reviews", icon: { glyph: "B", color: "#003580" } }
]);

/**
 * Resolve whether auto-start is enabled for a platform key, given the
 * preference object loaded from chrome.storage.sync. Treats undefined as
 * `true` so that platforms newly added in a future release are enabled by
 * default rather than silently off.
 */
export function isPlatformAutoStartEnabled(prefs, platformKey) {
  if (!platformKey) return false;
  if (!prefs || typeof prefs !== "object") return true;
  const value = prefs[platformKey];
  return value === undefined ? true : !!value;
}
