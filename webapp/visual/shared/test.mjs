/** Browser fixture for Telemetry visual recipes. */
import { expect, test as base } from '@playwright/test'

const FIXED_TIME = '2025-12-01T12:00:00.000Z'
const SNAPSHOT_ATTACHMENT = 'verified-visual-snapshot'
const isMockedPath = (path) => /^\/(?:api|local)(?:\/|$)/.test(path)

function isStaticRead(request, url, appOrigin) {
  const isRead = request.method() === 'GET' || request.method() === 'HEAD'
  return isRead && url.origin === appOrigin && !isMockedPath(url.pathname)
}

export const test = base.extend({
  browserGuard: async ({ context, baseURL }, provide) => {
    const fixtures = new Map()
    const errors = new Set()
    const allowedConsoleErrors = []
    const appOrigin = new URL(baseURL).origin

    context.on('weberror', (event) => errors.add(`Uncaught page error: ${event.error()}`))
    context.on('console', (message) => {
      if (message.type() !== 'error') return
      const { url } = message.location()
      const text = message.text()
      const allowed = allowedConsoleErrors.some(({ pattern, pathname }) => {
        const matchesText =
          typeof pattern === 'string' ? text === pattern : text.search(pattern) >= 0
        return matchesText && (!pathname || (url && new URL(url).pathname === pathname))
      })
      if (!allowed) errors.add(`Console error: ${text} (${url})`)
    })
    context.on('request', (request) => {
      // Playwright routes only the first hop of a redirect. The container also has no egress.
      if (!request.redirectedFrom()) return
      const url = new URL(request.url())
      if (!isStaticRead(request, url, appOrigin)) {
        errors.add(`Unexpected redirect: ${request.method()} ${url.origin}${url.pathname}`)
      }
    })

    await context.route('**/*', async (route) => {
      const request = route.request()
      const url = new URL(request.url())
      const key = `${request.method()} ${url.pathname}`
      if (url.origin === appOrigin && fixtures.has(key)) {
        const body = fixtures.get(key)
        if (typeof body === 'function') {
          await body(route)
          return
        }
        await route.fulfill({ json: body })
        return
      }

      if (isStaticRead(request, url, appOrigin)) {
        await route.continue()
        return
      }

      errors.add(`Unexpected request: ${request.method()} ${url.origin}${url.pathname}`)
      await route.abort('blockedbyclient')
    })

    await context.routeWebSocket('**/*', (socket) => {
      const url = new URL(socket.url())
      errors.add(`Unexpected WebSocket: ${url.origin}${url.pathname}`)
      socket.close({ code: 1008, reason: 'Unexpected visual test connection' })
    })

    /** Register a JSON response or route handler for an exact method and pathname. */
    function api(method, pathname, body) {
      if (!isMockedPath(pathname) || /[?#]/.test(pathname) || body === undefined) {
        throw new Error(`Invalid visual API fixture ${method} ${pathname}`)
      }
      const key = `${method.toUpperCase()} ${pathname}`
      if (fixtures.has(key)) throw new Error(`Duplicate visual API fixture ${key}`)
      fixtures.set(key, body)
    }

    /** Permit a specific console error for a negative UI state. */
    function allowConsoleError(pattern, pathname) {
      allowedConsoleErrors.push({ pattern, pathname })
    }

    function assertClean() {
      expect([...errors], 'Browser and network errors').toEqual([])
    }

    await provide({ api, allowConsoleError, assertClean })
    assertClean()
  },

  api: async ({ browserGuard }, provide) => provide(browserGuard.api),
  allowConsoleError: async ({ browserGuard }, provide) => provide(browserGuard.allowConsoleError),

  // The automatic fixture wraps the callback and captures its final viewport.
  capture: [
    async ({ page, browserGuard }, provide, testInfo) => {
      const captureMode = process.env.VISUAL_MODE === 'capture'
      const updatePolicy = captureMode ? 'all' : 'none'
      if (testInfo.config.updateSnapshots !== updatePolicy) {
        throw new Error(
          `Visual ${captureMode ? 'capture' : 'verification'} requires ${updatePolicy} snapshot updates`,
        )
      }

      await page.clock.setFixedTime(FIXED_TIME)
      await provide()
      if (testInfo.status !== 'passed') return

      await page.evaluate(async () => {
        await document.fonts.ready
      })
      browserGuard.assertClean()
      if (!/^[a-z][a-z0-9-]+$/.test(testInfo.title)) {
        throw new Error(`Invalid visual snapshot ID ${testInfo.title}`)
      }
      const filename = `${testInfo.title}.png`
      // Chromium rounded-edge rasterization varied in CI by up to 2 RGB levels
      // in lab-radio (28 pixels) and lab-safety (4), and 3 in lab-overtake (6).
      // Keep maxDiffPixels at zero.
      const roundedEdgeJitter = ['lab-radio.png', 'lab-safety.png', 'lab-overtake.png'].includes(
        filename,
      )
      await expect(page).toHaveScreenshot(filename, roundedEdgeJitter ? { threshold: 0.01 } : {})
      await testInfo.attach(SNAPSHOT_ATTACHMENT, { body: filename, contentType: 'text/plain' })
    },
    { auto: true },
  ],
})

export { expect }
