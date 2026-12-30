/** Drives the ten Race Analysis views against local API responses. */

import { test, expect } from '../shared/test.mjs'
import {
  ANSWER,
  ARTICLE,
  GP,
  QUESTION,
  RADIO_LAP,
  RADIO_TEXT,
  raceData,
  radioAnalysis,
  radioCorpus,
  radioLapState,
  regulationAnswer,
} from './fixtures.mjs'

const RACE_URL = `/race?gp=${encodeURIComponent(GP)}`
const SELECTED_DRIVERS = '&drivers=NOR,VER'
const GAP_CHART = 'Gap to the car ahead and behind, per lap, with undercut and overcut zones'
const CONSISTENCY_CHART = 'Consecutive laps each driver stayed in the same gap-ahead window'
const CHART_ENTRANCE_MS = 2_000
const TYRE_TOOLTIP_AXIS = 'Tyre life 3 laps'

function registerRace(api, { loadFrame = true } = {}) {
  api('GET', '/api/v1/strategy/available-gps', { gps: [GP] })
  api('GET', '/api/v1/strategy/radio-available-gps', { gps: [GP] })
  if (loadFrame) api('GET', '/api/v1/telemetry/race-data', raceData)
}

async function showTyreChart(page, label, title) {
  await expect(page.getByRole('tab', { name: 'Tyres', exact: true })).toHaveAttribute(
    'aria-selected',
    'true',
  )
  const tab = page.getByRole('tab', { name: label, exact: true })
  await tab.click()
  await expect(tab).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByRole('heading', { name: title, exact: true })).toBeVisible()
  return page.getByRole('img', { name: `${title} chart`, exact: true })
}

async function checkChartTooltip(page, chart, labels, axis) {
  const canvas = chart.locator('canvas')
  await expect(canvas).toBeVisible()
  await canvas.scrollIntoViewIfNeeded()
  await page.evaluate(async () => {
    await document.fonts.ready
  })
  const bounds = await canvas.boundingBox()
  await canvas.hover({ position: { x: bounds.width * 0.53, y: bounds.height * 0.5 } })
  const tooltipAxis = chart.getByText(axis, { exact: true })
  await expect(tooltipAxis).toBeVisible()
  for (const label of labels) {
    await expect(chart.getByText(label, { exact: true })).toBeVisible()
  }
  await page.mouse.move(0, 0)
  await expect(tooltipAxis).toBeHidden()
  // ZRender runs on wall time. The shared clock and CSS animation controls
  // otherwise leave the canvas traces frozen at the start of their sweep.
  const wallTime = await page.evaluate(() => Date.now())
  await page.clock.setFixedTime(wallTime + CHART_ENTRANCE_MS)
  await expect
    .poll(() => canvas.evaluate(hasNorrisTrace), { message: 'Norris trace reaches the right half' })
    .toBe(true)
  await expect(canvas).toBeInViewport({ ratio: 0.95 })
}

function hasNorrisTrace(canvas) {
  // Sample inside the plot, away from legends, axes and toolbox controls.
  const { width, height } = canvas
  const { data } = canvas
    .getContext('2d')
    .getImageData(
      Math.floor(width * 0.65),
      Math.floor(height * 0.15),
      Math.floor(width * 0.25),
      Math.floor(height * 0.75),
    )

  for (let index = 0; index < data.length; index += 4) {
    const red = data[index]
    const green = data[index + 1]
    const blue = data[index + 2]
    const alpha = data[index + 3]
    if (red > 200 && green > 80 && green < 170 && blue < 60 && alpha > 150) return true
  }
  return false
}

async function frameTyreChart(page, chart, footer) {
  // The graph is the last panel. Scrolling to the end keeps its axes and
  // footer in view and puts the sticky context over a repeatable background.
  await chart.evaluate((element) => {
    const scrollPane = element.closest('.f1sl-route-enter')
    scrollPane.scrollTo({ top: scrollPane.scrollHeight, behavior: 'instant' })
  })
  await expect(chart).toBeInViewport({ ratio: 1 })
  if (footer) await expect(page.getByText(footer, { exact: true })).toBeInViewport()
}

test('race-speed', async ({ page, api }) => {
  registerRace(api)
  await page.goto(RACE_URL + SELECTED_DRIVERS)
  const chart = await showTyreChart(page, 'Speed', 'Speed vs tyre age (km/h)')
  const hard = page.getByRole('button', { name: 'Hard', exact: true })
  await hard.click()
  await expect(hard).toHaveAttribute('aria-pressed', 'true')
  await checkChartTooltip(
    page,
    chart,
    ['NOR · Hard S2 · Sector 1', 'VER · Hard S2 · Sector 2', 'NOR · Hard S2 · Finish line'],
    TYRE_TOOLTIP_AXIS,
  )
  await frameTyreChart(page, chart, 'Line style = sector: solid S1, dashed S2, dotted FL')
})

const DEGRADATION_VIEWS = [
  {
    id: 'race-fuel',
    tab: 'Fuel-adj',
    title: 'Fuel-adjusted degradation (s/lap)',
    tooltip: ['NOR · Medium S1 0.21s', 'VER · Hard S2 0.17s'],
  },
  {
    id: 'race-adjustment',
    tab: 'Raw vs adj',
    title: 'Regular vs fuel-adjusted degradation (s/lap)',
    tooltip: ['NOR · Medium S1 · regular 0.10s', 'NOR · Medium S1 · adjusted 0.21s'],
    footer: 'Bold = fuel-adjusted, faint = raw',
  },
  {
    id: 'race-rate',
    tab: 'Rate',
    title: 'Degradation rate (s/lap)',
    tooltip: ['NOR · Medium S1 0.10s', 'VER · Hard S2 0.08s'],
  },
  {
    id: 'race-percent',
    tab: 'Deg %',
    title: 'Fuel-adjusted degradation (%)',
    tooltip: ['NOR · Medium S1 0.13%', 'VER · Hard S2 0.10%'],
  },
]

for (const { id, tab, title, tooltip, footer } of DEGRADATION_VIEWS) {
  test(id, async ({ page, api }) => {
    registerRace(api)
    await page.goto(RACE_URL + SELECTED_DRIVERS)
    const chart = await showTyreChart(page, tab, title)
    await checkChartTooltip(page, chart, tooltip, TYRE_TOOLTIP_AXIS)
    await frameTyreChart(page, chart, footer)
  })
}

test('race-gaps', async ({ page, api }) => {
  registerRace(api)
  // An adjacent pair shares an interval, so two lines would paint on top of each other.
  await page.goto(`${RACE_URL}&drivers=NOR,LEC`)
  const gaps = page.getByRole('tab', { name: 'Gaps', exact: true })
  await gaps.click()
  await expect(gaps).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByRole('img', { name: CONSISTENCY_CHART }).locator('canvas')).toBeVisible()
  await checkChartTooltip(
    page,
    page.getByRole('img', { name: GAP_CHART }),
    ['NOR behind 1.84s', 'LEC ahead 2.24s'],
    'Lap 6',
  )
})

test('race-windows', async ({ page, api }) => {
  registerRace(api)
  await page.goto(RACE_URL)
  await page.getByRole('tab', { name: 'Gaps', exact: true }).click()
  await page.mouse.move(0, 0)
  const panel = page.getByRole('tabpanel', { name: 'Gaps', exact: true })
  await expect(panel.getByRole('heading', { name: 'Strategic windows summary' })).toBeInViewport()
  const verstappen = panel.getByText('VER', { exact: true }).locator('..')
  await expect(
    verstappen.getByRole('button', { name: 'Undercut opps 4', exact: true }),
  ).toBeInViewport()
  await expect(
    verstappen.getByRole('button', { name: 'Overcut opps 4', exact: true }),
  ).toBeInViewport()
  await expect(
    verstappen.getByRole('button', { name: 'Defensive needed 4', exact: true }),
  ).toBeInViewport()
})

test('race-radio', async ({ page, api }) => {
  registerRace(api)
  api('GET', '/api/v1/strategy/radio-laps', radioCorpus)
  api('GET', '/api/v1/strategy/lap-state', radioLapState)
  api('POST', '/api/v1/strategy/radio', async (route) => {
    expect(route.request().postDataJSON()).toEqual({
      lap_state: radioLapState,
      radio_msgs: [{ driver: 'NOR', lap: RADIO_LAP, text: RADIO_TEXT }],
    })
    await route.fulfill({ json: radioAnalysis })
  })
  await page.goto(`${RACE_URL}&tab=radio`)
  const call = page.getByRole('button', { name: `Lap ${RADIO_LAP} ${RADIO_TEXT}`, exact: true })
  await call.click()
  await expect(call).toHaveAttribute('aria-pressed', 'true')
  await page.getByRole('button', { name: 'Analyse radio' }).click()
  await page.mouse.move(0, 0)
  await expect(page.getByRole('blockquote')).toHaveText(RADIO_TEXT)
  await expect(page.getByText('NEGATIVE', { exact: true })).toBeInViewport()
  await expect(page.getByText('PROBLEM', { exact: true })).toBeInViewport()
})

test('race-regs', async ({ page, api }) => {
  registerRace(api, { loadFrame: false })
  api('POST', '/api/v1/strategy/rag', async (route) => {
    expect(route.request().postDataJSON()).toEqual({ question: QUESTION })
    await route.fulfill({ json: regulationAnswer })
  })
  await page.goto('/race?tab=regs')
  await page.getByRole('textbox', { name: 'Ask the regulations' }).fill(QUESTION)
  await page.getByRole('button', { name: 'Ask', exact: true }).click()
  await page.mouse.move(0, 0)
  await expect(page.getByText('Cites', { exact: true })).toBeInViewport()
  await expect(page.getByText(ARTICLE, { exact: true }).filter({ visible: true })).toHaveCount(2)
  await expect(page.getByText(ANSWER, { exact: true })).toBeInViewport()
  await expect(page.getByText('Sporting Regs · 2025', { exact: true })).toBeInViewport()
})

test('race-data', async ({ page, api }) => {
  registerRace(api)
  await page.goto(RACE_URL)
  const dataset = page.getByRole('tab', { name: 'Dataset', exact: true })
  await dataset.click()
  await expect(dataset).toHaveAttribute('aria-selected', 'true')
  const speeds = page.getByRole('tab', { name: 'Speeds', exact: true })
  await speeds.click()
  await page.mouse.move(0, 0)
  await expect(speeds).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByText('36 rows · 6 columns', { exact: true })).toBeVisible()
  await expect(page.getByRole('columnheader', { name: 'Speed Trap' })).toBeVisible()
  await expect(
    page.getByRole('row', { name: 'NOR 1 272 305 285 321', exact: true }),
  ).toBeInViewport()
})
