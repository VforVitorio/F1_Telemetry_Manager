import { test, expect } from '../shared/test.mjs'
import { expectPainted } from '../strategy/assertions.mjs'
import {
  MOMENT,
  WINDOW,
  registerAgent,
  registerContext,
  registerPaceRange,
  registerTyreRange,
} from '../strategy/fixtures.mjs'

async function openBench({ page, api }) {
  registerContext(api)
  await page.goto(`/lab?${MOMENT}&${WINDOW}`)
}

async function selectModel(page, name) {
  const tab = page.getByRole('tab', { name })
  await tab.click()
  await expect(tab).toHaveAttribute('aria-selected', 'true')
}

function runButton(page) {
  return page.getByRole('button', { name: 'Run', exact: true })
}

test('lab-ready', async ({ page, api }) => {
  await openBench({ page, api })
  await expect(page.getByRole('button', { name: 'Grand Prix' })).toHaveText('Bahrain')
  await expect(page.getByRole('button', { name: 'Driver', exact: true })).toHaveText('NOR')
  await expect(page.getByText('L17 - L22', { exact: true })).toBeInViewport()
  await expect(page.getByRole('heading', { name: 'Race pace' })).toBeInViewport()
  await expect(runButton(page)).toBeEnabled()
  await expect(page.getByText('Run history', { exact: true })).toHaveCount(0)
})

test('lab-pace', async ({ page, api }) => {
  registerPaceRange(api)
  await openBench({ page, api })
  await runButton(page).click()
  await expect(page.getByText('95.42s', { exact: true })).toBeInViewport()
  await expect(page.getByRole('heading', { name: 'Actual vs predicted lap time' })).toBeInViewport()
  await expectPainted(page, page.locator('canvas'))
})

test('lab-tyre', async ({ page, api }) => {
  registerAgent(api, 'tire')
  registerTyreRange(api)
  await openBench({ page, api })
  await selectModel(page, /^Tyre degradation/)
  await runButton(page).click()
  await expect(page.getByText('0.054 s/lap', { exact: true })).toBeInViewport()
  await expect(page.getByText('≈ L34 · P10 +8 · P90 +17', { exact: true })).toBeInViewport()
  await expectPainted(page, page.locator('canvas'))
})

test('lab-overtake', async ({ page, api }) => {
  registerAgent(api, 'situation')
  await openBench({ page, api })
  await selectModel(page, /^Overtake/)
  await runButton(page).click()
  await expect(page.getByRole('heading', { name: 'Overtake probability' })).toBeInViewport()
  await expect(page.getByText('Action threshold 80%', { exact: true })).toBeInViewport()
  await expect(page.getByText('DRS', { exact: true })).toBeInViewport()
  await expectPainted(page, page.locator('canvas'))
})

test('lab-safety', async ({ page, api }) => {
  registerAgent(api, 'situation')
  await openBench({ page, api })
  await selectModel(page, /^Safety car/)
  await runButton(page).click()
  await expect(page.getByRole('heading', { name: 'SC probability (3 laps)' })).toBeInViewport()
  await expect(page.getByText('Season base', { exact: true })).toBeInViewport()
  await expect(page.getByText('34%', { exact: true })).toBeInViewport()
  await expectPainted(page, page.locator('canvas'))
})

test('lab-pit', async ({ page, api }) => {
  registerAgent(api, 'pit')
  await openBench({ page, api })
  await selectModel(page, /^Pit strategy/)
  await runButton(page).click()
  await expect(page.getByText('STAY OUT', { exact: true })).toBeInViewport()
  await expect(page.getByText('L34', { exact: true }).first()).toBeInViewport()
  await expect(page.getByRole('heading', { name: 'Stop duration (s)' })).toBeInViewport()
  await expectPainted(page, page.locator('canvas'))
})

test('lab-radio', async ({ page, api }) => {
  const message = 'Box this lap for medium tyres.'
  api('GET', '/api/v1/strategy/radio-laps', { drivers: [] })
  api('POST', '/api/v1/strategy/radio', async (route) => {
    expect(route.request().postDataJSON().radio_msgs).toEqual([
      { driver: 'UNK', lap: 1, text: message },
    ])
    await route.fulfill({
      json: {
        agent: 'radio',
        result: {
          radio_events: [
            {
              message,
              timestamp: null,
              analysis: {
                sentiment: 'NEUTRAL',
                sentiment_score: 0.92,
                intent: 'ORDER',
                intent_confidence: 0.96,
                entities: [{ text: 'medium tyres', label: 'TYRE' }],
              },
            },
          ],
          alerts: [],
          corrections: [],
          rcm_events: [],
          reasoning: 'The engineer instructs the driver to pit for medium tyres.',
        },
      },
    })
  })
  await openBench({ page, api })
  await selectModel(page, /^Team radio/)
  await page.getByRole('tab', { name: 'Free text' }).click()
  await page.getByRole('textbox').fill(message)
  await page.getByRole('button', { name: 'Analyse radio' }).click()
  await expect(page.getByText('ORDER', { exact: true })).toBeInViewport()
  await expect(page.getByText('NEUTRAL', { exact: true })).toBeInViewport()
})

test('lab-history', async ({ page, api }) => {
  registerPaceRange(api)
  await openBench({ page, api })
  await runButton(page).click()
  const earlier = page.getByRole('button', { name: /^Laps 17-22/ })
  await expect(earlier).toBeVisible()
  const maximum = page.getByRole('slider', { name: 'Range maximum' })
  await maximum.press('ArrowLeft')
  await expect(maximum).toHaveAttribute('aria-valuenow', '21')
  await runButton(page).click()
  const latest = page.getByRole('button', { name: /^Laps 17-21/ })
  await expect(latest).toBeVisible()
  await latest.scrollIntoViewIfNeeded()
  await expect(page.getByText('Run history', { exact: true })).toBeInViewport()
  await expect(earlier).toBeInViewport()
  await expect(latest).toBeInViewport()
  await expect(page.getByText('95.29s', { exact: true })).toBeInViewport()
  await expectPainted(page, page.locator('canvas'))
})
