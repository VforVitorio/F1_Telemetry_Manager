import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createMemoryHistory, createRouter, RouterProvider } from '@tanstack/react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { router as appRouter } from '@/app/router'
import { ToastProvider } from '@/components/Toast'
import { TooltipProvider } from '@/components/Tooltip'
import { api } from '@/lib/api/client'
import { SESSION_SETUP_KEY } from './sessionSetup'
import { useSessionsStore } from './sessionsStore'

// JSDOM cannot paint the preview charts.
vi.mock('@/charts/ReactECharts', () => ({ default: () => null }))

const RACE = { year: 2025, gp: 'Bahrain Grand Prix', session: 'R', drivers: 'VER,LEC' }
const ONBOARDED_KEY = 'f1sl.onboarded.v1'

const warmup = vi.fn()
let driverGate: Promise<void> | undefined

function renderApp(initialUrl = '/') {
  const router = createRouter({
    routeTree: appRouter.routeTree,
    history: createMemoryHistory({ initialEntries: [initialUrl] }),
  })
  const client = new QueryClient()
  render(
    <QueryClientProvider client={client}>
      <TooltipProvider>
        <ToastProvider>
          <RouterProvider router={router} />
        </ToastProvider>
      </TooltipProvider>
    </QueryClientProvider>,
  )
  return router
}

async function openSetup() {
  fireEvent.click(await screen.findByRole('button', { name: 'Set up session' }))
  return within(await screen.findByRole('dialog', { name: 'Set up session' }))
}

async function choose(field: HTMLElement, text: string) {
  await waitFor(() => expect(field).not.toHaveAttribute('aria-busy', 'true'))
  fireEvent.click(field)
  fireEvent.click(await screen.findByRole('option', { name: text }))
}

describe('Home session setup', () => {
  beforeEach(() => {
    driverGate = undefined
    vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
    localStorage.clear()
    useSessionsStore.setState({ sessions: [] })
    warmup.mockReset().mockResolvedValue(new Response(null, { status: 202 }))
    vi.stubGlobal('fetch', warmup)
    vi.spyOn(api, 'GET').mockImplementation(async (path) => {
      const response = new Response()
      if (path === '/api/v1/telemetry/gps') {
        return { data: { gps: [RACE.gp, 'Monaco Grand Prix'] }, response }
      }
      if (path === '/api/v1/telemetry/sessions') {
        return { data: { sessions: ['R', 'Q'] }, response }
      }
      if (path === '/api/v1/telemetry/drivers') {
        await driverGate
        return { data: { drivers: [{ code: 'VER' }, { code: 'LEC' }] }, response }
      }
      throw new Error(`Unexpected request to ${path}`)
    })
  })

  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it('resets every downstream selection in the draft and discards it on Cancel', async () => {
    localStorage.setItem(SESSION_SETUP_KEY, JSON.stringify(RACE))
    renderApp()
    await screen.findByRole('button', { name: 'Remove LEC' }, { timeout: 3500 })
    const form = await openSetup()
    await choose(form.getByRole('button', { name: 'Session' }), 'Q')
    expect(form.queryByRole('button', { name: 'Remove LEC' })).toBeNull()
    await choose(form.getByRole('button', { name: 'Grand Prix' }), 'Monaco Grand Prix')
    expect(form.getByRole('button', { name: 'Session' })).toHaveTextContent('Select session')
    await choose(form.getByRole('button', { name: 'Year' }), '2024')
    expect(form.getByRole('button', { name: 'Grand Prix' })).toHaveTextContent('Select GP')
    expect(form.getByRole('button', { name: 'Apply' })).toBeDisabled()

    fireEvent.click(form.getByRole('button', { name: 'Cancel' }))
    expect(screen.getByRole('button', { name: 'Year' })).toHaveTextContent('2025')
    expect(screen.getByRole('button', { name: 'Grand Prix' })).toHaveTextContent(RACE.gp)
    expect(screen.getByRole('button', { name: 'Session' })).toHaveTextContent('R')
    expect(screen.getByRole('button', { name: 'Remove LEC' })).toBeInTheDocument()
    expect(localStorage.getItem(SESSION_SETUP_KEY)).toBe(JSON.stringify(RACE))
    expect(warmup).not.toHaveBeenCalled()
    expect(useSessionsStore.getState().sessions).toEqual([])
  })

  it('applies without navigating, warms once and disables the non-2025 Strategy launch', async () => {
    const router = renderApp()
    const form = await openSetup()
    expect(form.getByRole('button', { name: 'Apply' })).toBeDisabled()
    await choose(form.getByRole('button', { name: 'Year' }), '2024')
    await choose(form.getByRole('button', { name: 'Grand Prix' }), RACE.gp)
    await choose(form.getByRole('button', { name: 'Session' }), 'R')
    expect(warmup).not.toHaveBeenCalled()
    expect(localStorage.getItem(SESSION_SETUP_KEY)).toBeNull()

    fireEvent.click(form.getByRole('button', { name: 'Apply' }))
    expect(router.state.location.href).toBe('/')
    expect(useSessionsStore.getState().sessions).toEqual([])
    expect(localStorage.getItem(SESSION_SETUP_KEY)).toBe(
      JSON.stringify({ year: 2024, gp: RACE.gp, session: 'R' }),
    )
    expect(warmup).toHaveBeenCalledExactlyOnceWith(
      '/api/v1/telemetry/prewarm?year=2024&gp=Bahrain+Grand+Prix&session=R',
      { method: 'POST' },
    )
    expect(screen.getByRole('button', { name: 'Strategy' })).toBeDisabled()
    expect(screen.getByRole('link', { name: 'Open in Dashboard' })).toHaveAttribute(
      'href',
      expect.stringContaining('year=2024'),
    )

    const driverEdit = await openSetup()
    await choose(driverEdit.getByRole('combobox', { name: 'Drivers (max 3)' }), 'VER')
    fireEvent.keyDown(screen.getByPlaceholderText('Search...'), { key: 'Escape' })
    fireEvent.click(driverEdit.getByRole('button', { name: 'Apply' }))
    expect(warmup).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('button', { name: 'Remove VER' })).toBeInTheDocument()
    expect(JSON.parse(localStorage.getItem(SESSION_SETUP_KEY) ?? '')).toEqual({
      year: 2024,
      gp: RACE.gp,
      session: 'R',
      drivers: 'VER',
    })
  })

  it.each([
    { stored: { ...RACE, year: 2099 }, expected: ['Select year', 'Select GP', 'Select session'] },
    { stored: { ...RACE, gp: 'Retired GP' }, expected: ['2025', 'Select GP', 'Select session'] },
    { stored: { ...RACE, session: 'Old' }, expected: ['2025', RACE.gp, 'Select session'] },
  ])(
    'drops a stale field and its dependents before exposing launch links ($expected)',
    async ({ stored, expected }) => {
      localStorage.setItem(SESSION_SETUP_KEY, JSON.stringify(stored))
      renderApp()
      const form = await openSetup()
      for (const [index, label] of ['Year', 'Grand Prix', 'Session'].entries()) {
        expect(form.getByRole('button', { name: label })).toHaveTextContent(expected[index]!)
      }
      expect(form.getByRole('button', { name: 'Apply' })).toBeDisabled()
      expect(form.queryByRole('button', { name: 'Remove VER' })).toBeNull()
      expect(warmup).not.toHaveBeenCalled()
      expect(localStorage.getItem(SESSION_SETUP_KEY)).toBe(JSON.stringify(stored))
    },
  )

  it('restores valid drivers only and enables the 2025 Strategy link', async () => {
    localStorage.setItem(SESSION_SETUP_KEY, JSON.stringify({ ...RACE, drivers: 'VER,OLD,LEC' }))
    renderApp()
    await screen.findByRole('button', { name: 'Remove LEC' })
    expect(screen.getByRole('button', { name: 'Strategy' }).closest('a')).toHaveAttribute(
      'href',
      expect.stringMatching(/^\/strategy\?.*driver=VER.*rival=LEC/),
    )
    expect(screen.queryByRole('button', { name: 'Remove OLD' })).toBeNull()
    expect(warmup).not.toHaveBeenCalled()
  })

  it('blocks every launch and an immediately opened setup until saved drivers are checked', async () => {
    let releaseDrivers = () => {}
    driverGate = new Promise<void>((resolve) => {
      releaseDrivers = resolve
    })
    localStorage.setItem(SESSION_SETUP_KEY, JSON.stringify(RACE))
    renderApp()

    const form = await openSetup()
    await waitFor(() => expect(form.getByRole('status')).toHaveTextContent('Loading drivers…'))
    expect(form.getByRole('button', { name: 'Apply' })).toBeDisabled()
    fireEvent.click(form.getByRole('button', { name: 'Cancel' }))

    for (const name of ['Open in Dashboard', 'Comparison', 'Strategy']) {
      const launch = screen.getByRole('button', { name })
      expect(launch).toBeDisabled()
      expect(launch).toHaveAccessibleDescription('Loading drivers…')
    }

    const reopenedForm = await openSetup()
    await act(() => releaseDrivers())
    expect(await reopenedForm.findByRole('button', { name: 'Remove LEC' })).toBeVisible()
    expect(reopenedForm.getByRole('button', { name: 'Apply' })).toBeEnabled()
    fireEvent.click(reopenedForm.getByRole('button', { name: 'Cancel' }))

    expect(screen.getByRole('button', { name: 'Open in Dashboard' }).closest('a')).toHaveAttribute(
      'href',
      expect.stringContaining('drivers=VER%2CLEC'),
    )
    expect(screen.getByRole('button', { name: 'Comparison' }).closest('a')).toHaveAttribute(
      'href',
      expect.stringContaining('drivers=VER%2CLEC'),
    )
    expect(screen.getByRole('button', { name: 'Strategy' }).closest('a')).toHaveAttribute(
      'href',
      expect.stringContaining('rival=LEC'),
    )
    expect(warmup).not.toHaveBeenCalled()
  })

  it('explains an empty catalog response and keeps Apply disabled', async () => {
    vi.mocked(api.GET).mockResolvedValueOnce({ response: new Response(null, { status: 503 }) })
    renderApp()
    fireEvent.click(await screen.findByRole('button', { name: 'Start' }))
    expect(localStorage.getItem(ONBOARDED_KEY)).toBe('1')
    expect(screen.queryByRole('dialog')).toBeNull()
    const viewTutorial = screen.getByRole('button', { name: 'View tutorial' })
    expect(viewTutorial).toHaveFocus()
    fireEvent.click(screen.getByRole('button', { name: 'Choose a session' }))
    const form = within(await screen.findByRole('dialog', { name: 'Set up session' }))
    await choose(form.getByRole('button', { name: 'Year' }), '2025')
    expect(await form.findByText('No Grands Prix are available for this year.')).toBeVisible()
    expect(form.getByRole('button', { name: 'Apply' })).toBeDisabled()
    fireEvent.click(form.getByRole('button', { name: 'Cancel' }))
    fireEvent.click(viewTutorial)
    const dialog = within(await screen.findByRole('dialog', { name: 'StratLab tutorial' }))
    fireEvent.click(await dialog.findByRole('button', { name: 'Skip' }, { timeout: 5000 }))
    await waitFor(() => expect(viewTutorial).toHaveFocus())
    expect(localStorage.getItem(SESSION_SETUP_KEY)).toBeNull()
    expect(warmup).not.toHaveBeenCalled()
  })

  it('keeps Help independent of acknowledgement and starts each launch at the first stop', async () => {
    const router = renderApp()
    const help = await screen.findByRole('button', { name: 'Help' })
    const backgroundKey = vi.fn()
    window.addEventListener('keydown', backgroundKey)

    try {
      fireEvent.click(help)
      const dialog = await screen.findByRole('dialog', { name: 'StratLab tutorial' })
      expect(dialog).toHaveAccessibleDescription('Explore the app with a sample session.')
      const next = await within(dialog).findByRole('button', { name: 'Next' })
      fireEvent.click(next)
      expect(within(dialog).getByRole('status')).toHaveTextContent('Step 2 of 6')
      fireEvent.keyDown(next, { key: 'O', ctrlKey: true, shiftKey: true })
      fireEvent.keyDown(window, { key: 'O', ctrlKey: true, shiftKey: true })
      expect(backgroundKey).not.toHaveBeenCalled()
      fireEvent.keyDown(next, { key: 'Escape' })
      await waitFor(() => expect(help).toHaveFocus())
      expect(localStorage.getItem(ONBOARDED_KEY)).toBeNull()

      fireEvent.click(screen.getByRole('button', { name: 'Skip' }))
      expect(localStorage.getItem(ONBOARDED_KEY)).toBe('1')
      cleanup()
      renderApp()
      const reopenedHelp = await screen.findByRole('button', { name: 'Help' })
      expect(screen.queryByRole('button', { name: 'Start' })).toBeNull()
      fireEvent.click(reopenedHelp)
      const reopenedDialog = within(
        await screen.findByRole('dialog', { name: 'StratLab tutorial' }),
      )
      expect(await reopenedDialog.findByRole('button', { name: 'Next' })).toBeEnabled()
      expect(reopenedDialog.getByRole('status')).toHaveTextContent('Step 1 of 6')
      fireEvent.click(reopenedDialog.getByRole('button', { name: 'Close tutorial' }))
      await waitFor(() => expect(reopenedHelp).toHaveFocus())
      expect(router.state.location.href).toBe('/')
      expect(localStorage.getItem(ONBOARDED_KEY)).toBe('1')
      expect(warmup).not.toHaveBeenCalled()
    } finally {
      window.removeEventListener('keydown', backgroundKey)
    }
  })

  it('leaves a conflicting Comparison deep link and its explicit gate alone', async () => {
    vi.stubGlobal('matchMedia', () => ({
      matches: true,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }))
    localStorage.setItem(SESSION_SETUP_KEY, JSON.stringify(RACE))
    const url = '/comparison?year=2023&gp=Monaco%20Grand%20Prix&session=R&drivers=VER,LEC'
    const router = renderApp(url)
    await screen.findByRole('button', { name: 'Compare' }, { timeout: 8000 })
    expect(screen.queryByRole('button', { name: 'Start' })).toBeNull()
    expect(screen.getByRole('button', { name: 'Help' })).toBeVisible()
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(router.state.location.search).toEqual({
      year: 2023,
      gp: 'Monaco Grand Prix',
      session: 'R',
      drivers: 'VER,LEC',
    })
    expect(api.GET).toHaveBeenCalledWith('/api/v1/telemetry/gps', {
      params: { query: { year: 2023 } },
    })
    expect(api.GET).not.toHaveBeenCalledWith('/api/v1/comparison/compare', expect.anything())
    expect(warmup).not.toHaveBeenCalled()
    await act(() => router.navigate({ to: '/' }))
    expect(await screen.findByRole('button', { name: 'Remove LEC' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Year' })).toHaveTextContent('2025')
    expect(screen.getByRole('button', { name: 'Start' })).toBeVisible()
  }, 10000)

  it('remembers Skip across Home mounts when storage is denied', async () => {
    const read = Storage.prototype.getItem
    const write = Storage.prototype.setItem
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(function (this: Storage, key) {
      if (key === ONBOARDED_KEY) throw new DOMException('Denied', 'SecurityError')
      return read.call(this, key)
    })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key, value) {
      if (key === ONBOARDED_KEY) throw new DOMException('Denied', 'SecurityError')
      write.call(this, key, value)
    })
    renderApp()
    fireEvent.click(await screen.findByRole('button', { name: 'Skip' }))
    expect(screen.queryByRole('button', { name: 'Start' })).toBeNull()
    cleanup()
    renderApp()
    expect(await screen.findByRole('button', { name: 'Set up session' })).toBeEnabled()
    expect(screen.queryByRole('button', { name: 'Start' })).toBeNull()
  })
})
