import { expect } from '../shared/test.mjs'

const CHART_SETTLE_MS = 2500

export async function expectPainted(page, canvas) {
  await expect(canvas).toBeVisible()
  await expect
    .poll(() =>
      canvas.evaluate((element) => {
        const { width, height } = element
        const context = element.getContext('2d')
        if (!context || width === 0 || height === 0) return false
        const { data } = context.getImageData(0, 0, width, height)
        return new Uint32Array(data.buffer).some((pixel) => pixel !== 0)
      }),
    )
    .toBe(true)

  // ZRender reads Date for animation time. Run the debounce timers and render
  // frames together so chart updates finish before returning to fixed time.
  await page.evaluate(() => document.fonts.ready.then(() => undefined))
  const wallTime = await page.evaluate(() => Date.now())
  await page.clock.setSystemTime(wallTime)
  await page.clock.runFor(CHART_SETTLE_MS)
  await page.clock.setFixedTime(wallTime + CHART_SETTLE_MS)
}
