import { test, expect } from '../shared/test.mjs'
import { DASHBOARD_URL, registerSessionOptions } from './fixtures.mjs'
import {
  expectSessionCharts,
  finishChartEntrance,
  lapChart,
  openDashboardSession,
  speedChart,
} from './session.mjs'

test('dash-empty', async ({ page, api }) => {
  registerSessionOptions(api)
  await page.goto(DASHBOARD_URL)
  await expect(page.getByRole('button', { name: 'Session', exact: true })).toHaveText('R')
  await expect(page.getByRole('combobox', { name: 'Drivers (max 3)' })).toBeEnabled()
  await expect(
    page.getByText('Choose up to three drivers above to load their lap times and telemetry.'),
  ).toBeInViewport()
})

test('dash-session', async ({ page, api }) => {
  await openDashboardSession(page, api)
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
  await expectSessionCharts(page)
})

test('dash-lap', async ({ page, api }) => {
  await openDashboardSession(page, api)
  await expectSessionCharts(page)

  const canvas = lapChart(page).locator('canvas')
  // Lap 22 is the central point and VER's slowest, near the top of the plot.
  const bounds = await canvas.boundingBox()
  const point = { x: 33 + bounds.width / 2, y: 64 }
  await canvas.hover({ position: point })
  await expect(lapChart(page).getByText('Lap 22', { exact: true })).toBeVisible()
  const selectedLap = page.waitForResponse((response) => {
    const url = new URL(response.url())
    return (
      url.pathname === '/api/v1/telemetry/lap-telemetry' &&
      url.searchParams.get('driver') === 'VER' &&
      url.searchParams.get('lap_number') === '22' &&
      response.ok()
    )
  })
  await canvas.click({ position: point })
  await selectedLap
  await page.mouse.move(0, 0)
  await expect(page.getByTitle('VER — Lap 22 telemetry loaded')).toBeVisible()
  await expect(page.getByTitle('LEC — Lap 21 telemetry loaded')).toBeVisible()
  const notification = page.getByText('VER lap 22 loaded', { exact: true })
  await expect(notification).toBeVisible()
  // Focus the notification viewport with its shortcut to pause auto-dismiss.
  await page.keyboard.press('F8')
  await expect(
    page.getByRole('region', { name: 'Notifications (F8)' }).getByRole('list'),
  ).toBeFocused()

  const speed = speedChart(page)
  await page.getByRole('heading', { name: 'Telemetry', exact: true }).evaluate((heading) => {
    heading.scrollIntoView({ block: 'start', behavior: 'instant' })
    heading.closest('.f1sl-route-enter').scrollBy({ top: -192, behavior: 'instant' })
  })
  const speedCanvas = speed.locator('canvas')
  await expect(speedCanvas).toBeInViewport({ ratio: 1 })
  await expect(page.getByRole('img', { name: 'Delta telemetry chart' })).toBeInViewport({
    ratio: 1,
  })
  await finishChartEntrance(page)
  // At 1664 m, VER's lap 22 reads 111 km/h while LEC's unchanged lap reads 120.
  await speedCanvas.hover({ position: { x: 254, y: 145 } })
  await expect(speed.getByText('111', { exact: true })).toBeVisible()
  await expect(speed.getByText('120', { exact: true })).toBeVisible()
  await page.mouse.move(0, 0)
  await expect(speed.getByText('111', { exact: true })).toBeHidden()
  await expect(notification).toBeInViewport()
})
