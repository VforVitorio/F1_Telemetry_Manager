import { test, expect } from '../shared/test.mjs'
import { expectSessionCharts, openDashboardSession } from '../dashboard/session.mjs'

test('theme-light', async ({ page, api }) => {
  await openDashboardSession(page, api)
  await page.getByRole('button', { name: 'Switch to light theme' }).click()
  await page.mouse.move(0, 0)
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'light')
  await expect(page.getByRole('button', { name: 'Switch to dark theme' })).toBeVisible()
  await expectSessionCharts(page)
})
