import { test, expect } from '../shared/test.mjs'
import { expectPainted } from './assertions.mjs'
import {
  MOMENT,
  RECOMMENDATION,
  WINDOW,
  registerAgent,
  registerContext,
  registerPaceRange,
  registerTyreRange,
} from './fixtures.mjs'

const RECOMMEND_PATH = '/api/v1/strategy/recommend'

async function openScenario({ page, api }, window = WINDOW) {
  registerContext(api)
  registerPaceRange(api)
  registerAgent(api, 'situation')
  await page.goto(`/strategy?${MOMENT}&${window}`)
  const cursor = page.getByRole('slider', { name: 'Race trace decision cursor' })
  await expect(cursor).toHaveAttribute('aria-valuetext', 'Lap 22')
  await expectPainted(page, cursor.locator('canvas'))
  await expect(page.getByText('34.0%', { exact: true })).toBeVisible()
}

async function completeRun({ page, api }) {
  api('POST', RECOMMEND_PATH, RECOMMENDATION)
  registerAgent(api, 'pace')
  await openScenario({ page, api })
  await page.getByRole('button', { name: 'Run strategy', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Download strategy JSON' })).toBeVisible()
}

async function openAgentTab(page, name) {
  const tab = page.getByRole('tab', { name, exact: true })
  await tab.click()
  await expect(tab).toHaveAttribute('aria-selected', 'true')
  return page.getByRole('tabpanel')
}

async function frameAgentPanel(page, panel) {
  await panel.evaluate((element) => element.scrollIntoView({ block: 'center' }))
  await expect(page.getByRole('heading', { name: 'Agent breakdown' })).toBeInViewport()
}

test('strategy-input', async ({ page, api }) => {
  await openScenario({ page, api }, 'laps=16-22')
  const minimum = page.getByRole('slider', { name: 'Range minimum' })
  await minimum.press('ArrowRight')
  await expect(page.getByRole('button', { name: 'Driver', exact: true })).toHaveText('NOR')
  await expect(minimum).toHaveAttribute('aria-valuenow', '17')
  await expect(page.getByRole('slider', { name: 'Range maximum' })).toHaveAttribute(
    'aria-valuenow',
    '22',
  )
  await expect(page.getByRole('slider', { name: 'Race trace decision cursor' })).toHaveAttribute(
    'aria-valuemin',
    '17',
  )
  await expect(page.getByText('Ready to run', { exact: true })).toBeInViewport()
  await expect(page.getByRole('button', { name: 'Run strategy', exact: true })).toBeEnabled()
})

test('strategy-running', async ({ page, api }) => {
  api('POST', RECOMMEND_PATH, async () => {
    // Keep the intercepted HTTP request pending until the browser context closes.
  })
  await openScenario({ page, api })
  const requested = page.waitForRequest(
    (request) => request.method() === 'POST' && new URL(request.url()).pathname === RECOMMEND_PATH,
  )
  await page.getByRole('button', { name: 'Run strategy', exact: true }).click()
  await requested
  await expect(page.getByText('Deliberating…', { exact: true })).toBeInViewport()
  const step = page.getByRole('listitem').and(page.locator('[aria-current="step"]'))
  await expect(step).toContainText('Building lap state…')
  await expect(step).toBeInViewport()
  await expect(page.getByRole('button', { name: 'Cancel', exact: true })).toBeInViewport()
})

test('strategy-decision', async ({ page, api }) => {
  await completeRun({ page, api })
  await expect(page.getByText('STAY OUT', { exact: true })).toBeInViewport()
  await expect(page.getByRole('img', { name: /^Confidence 86 percent/ })).toBeInViewport()
  await expect(page.getByText('stint ends ~lap 34', { exact: true })).toBeInViewport()
  await expectPainted(page, page.getByRole('tabpanel').locator('canvas'))
})

test('strategy-pace', async ({ page, api }) => {
  await completeRun({ page, api })
  const panel = await openAgentTab(page, 'Pace')
  await expectPainted(page, panel.locator('canvas'))
  await frameAgentPanel(page, panel)
  await expect(panel.getByText('95.418s', { exact: true })).toBeInViewport()
  await expect(panel.getByText('-0.42s', { exact: true })).toBeInViewport()
})

test('strategy-tire', async ({ page, api }) => {
  registerAgent(api, 'tire')
  registerTyreRange(api)
  await completeRun({ page, api })
  const panel = await openAgentTab(page, 'Tyres')
  await expectPainted(page, panel.locator('canvas'))
  await frameAgentPanel(page, panel)
  await expect(panel.getByText('Laps to cliff (P10 / P50 / P90)', { exact: true })).toBeInViewport()
  await expect(panel.getByText('12', { exact: true })).toBeInViewport()
})

test('strategy-situation', async ({ page, api }) => {
  await completeRun({ page, api })
  const panel = await openAgentTab(page, 'Situation')
  await expect(panel.getByText('Gap ahead', { exact: true })).toBeVisible()
  await frameAgentPanel(page, panel)
  await expect(panel.getByText('0.8s', { exact: true })).toBeInViewport()
  await expect(panel.getByText('-0.24s', { exact: true })).toBeInViewport()
  await expect(panel.getByRole('img', { name: /^Confidence 74 percent/ })).toBeInViewport()
})

test('strategy-pit', async ({ page, api }) => {
  registerAgent(api, 'pit')
  await completeRun({ page, api })
  const panel = await openAgentTab(page, 'Pit')
  await expect(panel.getByText('Recommended lap', { exact: true })).toBeVisible()
  await frameAgentPanel(page, panel)
  await expect(panel.getByText('Lap 34', { exact: true })).toBeInViewport()
  await expect(panel.getByText('Stop duration range (P05 / P95)', { exact: true })).toBeInViewport()
  await expect(panel.getByRole('img', { name: /^Confidence 62 percent/ })).toBeInViewport()
})
