/** Playwright visual catalog configuration for the pinned Linux Chromium image. */
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { defineConfig } from '@playwright/test'
import { CATALOG } from './visual/shared/catalog.mjs'

const BASE_URL = 'http://127.0.0.1:4173'
const webappDir = fileURLToPath(new URL('.', import.meta.url))
const visualDir = resolve(webappDir, 'visual')
const mode = process.env.VISUAL_MODE ?? 'verify'
const group = process.env.VISUAL_GROUP
const outputRoot = process.env.VISUAL_OUTPUT_DIR

if (mode !== 'capture' && mode !== 'verify') throw new Error(`Unknown VISUAL_MODE ${mode}`)
if (group && (mode !== 'capture' || !Object.hasOwn(CATALOG, group))) {
  throw new Error(`VISUAL_GROUP requires capture mode and a known group: ${group}`)
}
if (mode === 'capture' && (!outputRoot || process.env.CI)) {
  throw new Error('Candidate capture requires VISUAL_OUTPUT_DIR and is disabled in CI')
}

const outputDir = resolve(webappDir, outputRoot ?? 'test-results/visual')
const snapshotDir =
  mode === 'capture' ? resolve(outputDir, 'candidates') : resolve(visualDir, 'baselines')

export default defineConfig({
  testDir: visualDir,
  testMatch: group ? `${group}/${group}.spec.mjs` : '**/*.spec.mjs',
  outputDir: resolve(outputDir, 'artifacts'),
  snapshotPathTemplate: '{snapshotDir}/{arg}{ext}',
  snapshotDir,
  updateSnapshots: mode === 'capture' ? 'all' : 'none',
  reporter: [['list'], ['./visual/shared/catalog-reporter.mjs', { group, snapshotDir, visualDir }]],
  forbidOnly: true,
  workers: 1,
  retries: 0,
  use: {
    baseURL: BASE_URL,
    browserName: 'chromium',
    viewport: { width: 1440, height: 900 },
    deviceScaleFactor: 1,
    locale: 'en-US',
    timezoneId: 'UTC',
    colorScheme: 'dark',
    reducedMotion: 'reduce',
    serviceWorkers: 'block',
    storageState: {
      cookies: [],
      origins: [{ origin: BASE_URL, localStorage: [{ name: 'f1sl.onboarded.v1', value: '1' }] }],
    },
    trace: 'retain-on-failure',
  },
  expect: {
    toHaveScreenshot: {
      animations: 'disabled',
      caret: 'hide',
      scale: 'css',
      threshold: 0,
      maxDiffPixels: 0,
    },
  },
  webServer: {
    command: 'node visual/shared/server.mjs',
    url: BASE_URL,
    cwd: webappDir,
    reuseExistingServer: false,
  },
})
