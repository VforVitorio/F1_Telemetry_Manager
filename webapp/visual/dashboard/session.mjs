import { expect } from '../shared/test.mjs'
import { DASHBOARD_URL, SESSION_DRIVERS, registerDashboard } from './fixtures.mjs'

export function lapChart(page) {
  return page.getByRole('img', { name: 'Lap times by lap, per driver' })
}

export function speedChart(page) {
  return page.getByRole('img', { name: 'Speed telemetry chart' })
}

export async function openDashboardSession(page, api) {
  registerDashboard(api)
  await page.goto(DASHBOARD_URL + SESSION_DRIVERS)
  await expect(page.getByTitle('VER — Lap 23 telemetry loaded')).toBeVisible()
  await expect(page.getByTitle('LEC — Lap 21 telemetry loaded')).toBeVisible()
  await expect(speedChart(page).locator('canvas')).toBeVisible()
}

export async function finishChartEntrance(page) {
  // The runner holds Date.now fixed and leaves RAF running. ZRender needs
  // wall time to finish its initial sweep.
  await page.evaluate(() => document.fonts.ready.then(() => undefined))
  const time = await page.evaluate(() => Date.now())
  await page.clock.setFixedTime(time + 2_000)
}

export async function expectSessionCharts(page) {
  const canvas = lapChart(page).locator('canvas')
  const map = page.getByRole('img', { name: 'Circuit domination map', exact: false })
  await expect(canvas).toBeInViewport({ ratio: 1 })
  await expect(map).toBeInViewport({ ratio: 1 })
  await expect(map.locator('line')).toHaveCount(32)
  await expect(page.getByText('50%', { exact: true })).toHaveCount(2)
  await finishChartEntrance(page)
  await expect
    .poll(() =>
      canvas.evaluate((element) => {
        const x = Math.floor(element.width * 0.67)
        const { data } = element.getContext('2d').getImageData(x, 65, element.width - x - 30, 240)
        let red = false
        let blue = false
        for (let offset = 0; offset < data.length; offset += 4) {
          const [r, g, b, a] = data.subarray(offset, offset + 4)
          if (a < 180) continue
          red ||= r > 200 && g < 30 && b < 70
          blue ||= r < 75 && g > 80 && b > 175
          if (red && blue) return true
        }
        return false
      }),
    )
    .toBe(true)
}
