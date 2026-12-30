import { readFileSync } from 'node:fs'
import { test, expect } from '../shared/test.mjs'
import { SESSION_DRIVERS, SESSION_QUERY, registerSessionOptions } from '../dashboard/fixtures.mjs'
import { finishChartEntrance } from '../dashboard/session.mjs'

const COMPARISON_URL = `/comparison?${SESSION_QUERY}${SESSION_DRIVERS}`
const fixtureUrl = new URL(
  '../../src/features/comparison/replay/comparison-monaco-2023.fixture.json',
  import.meta.url,
)

async function openResult(page, api) {
  const { payload, reference } = JSON.parse(readFileSync(fixtureUrl, 'utf8'))
  registerSessionOptions(api)
  api('GET', '/api/v1/comparison/compare', async (route) => {
    const request = new URL(route.request().url())
    expect(Object.fromEntries(request.searchParams)).toEqual({
      ...reference.session,
      year: String(reference.session.year),
    })
    await route.fulfill({ json: payload })
  })

  await page.goto(COMPARISON_URL)
  await page.getByRole('button', { name: 'Compare', exact: true }).click()
  await page.mouse.move(0, 0)
  await expect(page.getByText('LEC+0.831s', { exact: true })).toBeInViewport()
  return reference.duration
}

function replaySlider(page) {
  return page.getByRole('slider', { name: 'Replay position' })
}

function trackMap(page) {
  return page.getByRole('img', { name: /^Track map: VER vs LEC/ })
}

function replayCard(page) {
  return page.getByLabel(/^Replay — press space/)
}

async function frameAboveBottom(locator) {
  await locator.evaluate((element) => {
    const offset = element.getBoundingClientRect().bottom - window.innerHeight + 20
    element.closest('.f1sl-route-enter').scrollBy({ top: offset, behavior: 'instant' })
  })
}

async function expectReplayCharts(page) {
  const map = trackMap(page)
  const replay = replayCard(page)
  await expect(map).toBeInViewport({ ratio: 1 })
  await expect(map.locator('canvas')).toHaveCount(2)
  for (const name of [/^Delta/, /^Speed/, /^Brake/, /^Throttle/]) {
    await expect(replay.getByRole('heading', { name })).toBeInViewport()
  }
  const canvases = replay.locator('canvas')
  await expect(canvases).toHaveCount(6)
  for (const canvas of await canvases.all()) {
    await expect(canvas).toBeInViewport({ ratio: 1 })
  }
  await finishChartEntrance(page)
}

test('compare-empty', async ({ page, api }) => {
  registerSessionOptions(api)
  await page.goto('/comparison')
  await expect(page.getByRole('button', { name: 'Year', exact: true })).toHaveText('Select year')
  await expect(page.getByRole('combobox', { name: 'Drivers (max 2)' })).toBeDisabled()
  await expect(page.getByRole('button', { name: 'Compare', exact: true })).toBeDisabled()
  await expect(
    page.getByText('Pick a Grand Prix, session and two drivers to compare their fastest laps.'),
  ).toBeInViewport()
})

test('compare-result', async ({ page, api }) => {
  await openResult(page, api)
  await frameAboveBottom(trackMap(page))
  await expect(page.getByText('LEC+0.831s', { exact: true })).toBeInViewport()
  await expect(page.getByText('1:15.773', { exact: true })).toBeInViewport()
  await expect(page.getByText('1:16.604', { exact: true })).toBeInViewport()
  await expect(replaySlider(page)).toHaveAttribute('aria-valuenow', '0')
  await expectReplayCharts(page)
})

test('compare-replay', async ({ page, api }) => {
  await page.clock.install({ time: await page.evaluate(() => Date.now()) })
  const duration = await openResult(page, api)
  const slider = replaySlider(page)
  const replay = replayCard(page)
  await replay.evaluate((element) => {
    const offset = element.getBoundingClientRect().top - 192
    element.closest('.f1sl-route-enter').scrollBy({ top: offset, behavior: 'instant' })
  })
  await expectReplayCharts(page)
  const movingTrack = trackMap(page).locator('canvas').last()
  const readTrackFrame = () => movingTrack.evaluate((canvas) => canvas.toDataURL())
  const initialFrame = await readTrackFrame()

  const play = page.getByRole('button', { name: 'Play', exact: true })
  await play.click()
  const pause = page.getByRole('button', { name: 'Pause', exact: true })
  await expect(pause).toHaveAttribute('aria-pressed', 'true')
  await pause.click()
  await expect(page.getByRole('status').filter({ hasText: 'Replay paused' })).toBeAttached()
  // Give the 10 Hz gap readout a full update interval before the paused seek.
  await page.clock.runFor(100)

  const scrubber = page.locator('[data-orientation="horizontal"]').filter({ has: slider })
  await scrubber.click()
  await page.mouse.move(0, 0)
  const midpoint = duration / 2
  await expect(slider).toHaveAttribute('aria-valuenow', '38.3')
  expect(Number(await slider.getAttribute('aria-valuenow'))).toBeCloseTo(midpoint, 2)
  await expect(slider).toHaveAttribute('aria-valuetext', '38.3s of 76.6 — LEC ahead 0.33s')
  await expect(page.getByTitle('Leader and on-track gap')).toHaveText(/LEC.*0\.33s/)
  await expect(page.getByText('0:38.3', { exact: true })).toBeInViewport()
  await expect(play).toHaveAttribute('aria-pressed', 'false')
  await expect(replay).toBeInViewport({ ratio: 1 })
  await expect.poll(async () => (await readTrackFrame()) !== initialFrame).toBe(true)
  await expectReplayCharts(page)
})
