import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'
import fs from 'node:fs/promises'
import path from 'node:path'

// Build-time injection for the MV3 service worker.
//
// `public/background.js` and the helpers under `public/analysis|comments|...`
// are NOT processed by Vite — they are copied verbatim to `dist/`. That means
// `import.meta.env.*` is unavailable to them. The popup (`src/`) IS bundled,
// so its imports of `public/constants/*.js` get inlined into the popup chunk.
//
// To keep a single source of truth for the extension config, every consumer
// reads `MAX_CONCURRENT_ANALYSES` from `analysisConfig.js`, which contains
// a sentinel string `__INJECT_MAX_CONCURRENT_ANALYSES__`. This plugin walks
// the build output after Vite finishes and string-replaces the sentinel in
// every `.js`/`.mjs` file (covering both the bundled popup and the raw-copied
// service worker). `parseInt` in `analysisConfig.js` falls back to 2 if the
// sentinel is left untouched (e.g. when running under `vite dev`).
function injectExtensionEnv({ maxConcurrentAnalyses, backendBaseUrl }) {
  const replacements = [
    ['__INJECT_MAX_CONCURRENT_ANALYSES__', String(maxConcurrentAnalyses)],
    ['__INJECT_BACKEND_BASE_URL__', String(backendBaseUrl)],
  ]

  return {
    name: 'inject-extension-env',
    apply: 'build',
    async closeBundle() {
      const distDir = path.resolve('dist')
      const walk = async (dir) => {
        let entries
        try {
          entries = await fs.readdir(dir, { withFileTypes: true })
        } catch {
          return
        }
        for (const entry of entries) {
          const full = path.join(dir, entry.name)
          if (entry.isDirectory()) {
            await walk(full)
            continue
          }
          if (!entry.isFile()) continue
          if (!/\.(js|mjs)$/.test(entry.name)) continue

          const original = await fs.readFile(full, 'utf8')
          let next = original
          for (const [token, value] of replacements) {
            if (next.includes(token)) {
              next = next.split(token).join(value)
            }
          }
          if (next !== original) {
            await fs.writeFile(full, next)
          }
        }
      }
      await walk(distDir)
    },
  }
}

// https://vite.dev/config/
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), 'VITE_')
  const parsed = parseInt(env.VITE_MAX_CONCURRENT_ANALYSES || '2', 10)
  const maxConcurrentAnalyses = Number.isFinite(parsed) && parsed > 0 ? parsed : 2

  // Backend URL injection. Empty / unset env keeps the localhost fallback in
  // analysisConfig.js, so dev builds never need a .env file. For production
  // builds, set `VITE_BACKEND_BASE_URL=https://api.example.com` (or whichever
  // host the FastAPI service is deployed to) before `npm run build`.
  const backendBaseUrl = (env.VITE_BACKEND_BASE_URL || '').trim()

  return {
    plugins: [
      vue(),
      injectExtensionEnv({ maxConcurrentAnalyses, backendBaseUrl }),
    ],
  }
})
