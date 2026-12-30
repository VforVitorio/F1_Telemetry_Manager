import { afterEach, describe, it, expect, vi } from 'vitest'
import { act, cleanup, render, screen, fireEvent } from '@testing-library/react'
import {
  createRootRoute,
  createRoute,
  createRouter,
  createMemoryHistory,
  RouterProvider,
  Outlet,
} from '@tanstack/react-router'
import { Rail } from './Rail'
import { TooltipProvider } from '@/components/Tooltip'
import { useUiStore } from '@/stores/ui'

// Rail owns the only non-trivial logic in the shell scaffold: toggling
// `railCollapsed` on the shared UI store. It renders <Link>, which throws
// outside a router context, so it's mounted through a real (memory-history)
// router rather than rendered bare — mirrors router.tsx's shape (root wraps
// an <Outlet/>, a single '/' route renders the component under test).
function renderRail() {
  const rootRoute = createRootRoute({ component: () => <Outlet /> })
  const indexRoute = createRoute({
    getParentRoute: () => rootRoute,
    path: '/',
    component: () => <Rail onHelp={() => {}} />,
  })
  const router = createRouter({
    routeTree: rootRoute.addChildren([indexRoute]),
    history: createMemoryHistory({ initialEntries: ['/'] }),
  })
  // Rail's collapse button uses <Tooltip>, which throws outside a
  // TooltipProvider — the real app mounts one in providers.tsx, so the test
  // supplies its own (same as the router context above).
  return render(
    <TooltipProvider>
      <RouterProvider router={router} />
    </TooltipProvider>,
  )
}

// The 7 nav links the redesigned rail must render, regardless of grouping —
// name (accessible name of the <Link>) paired with its route.
const NAV_LINKS: Array<[name: string, href: string]> = [
  ['Home', '/'],
  ['Dashboard', '/dashboard'],
  ['Comparison', '/comparison'],
  ['Lab', '/lab'],
  ['Strategy', '/strategy'],
  ['Race', '/race'],
  ['Chat', '/chat'],
]

const SECTION_LABELS = ['Telemetry', 'Pit wall', 'Assist']

describe('Rail', () => {
  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
    useUiStore.setState({ railCollapsed: useUiStore.getInitialState().railCollapsed })
  })

  it('shows the brand, routes and section labels before collapsing', async () => {
    useUiStore.setState({ railCollapsed: false })
    renderRail()

    const collapse = await screen.findByRole('button', { name: /collapse navigation/i })
    expect(screen.getByRole('link', { name: /f1 stratlab/i })).toHaveAttribute('href', '/')
    for (const [name, href] of NAV_LINKS) {
      expect(screen.getByRole('link', { name }), name).toHaveAttribute('href', href)
    }
    for (const label of SECTION_LABELS) {
      expect(screen.getByText(label)).toBeInTheDocument()
    }

    fireEvent.click(collapse)
    expect(useUiStore.getState().railCollapsed).toBe(true)
    expect(screen.getByRole('button', { name: /expand navigation/i })).toBeInTheDocument()
  })

  it('keeps collapsed links accessible and restores the section labels on expand', async () => {
    useUiStore.setState({ railCollapsed: true })
    renderRail()

    // Section eyebrows are fully unmounted when collapsed (swapped for a
    // plain divider rule), not just visually hidden — there's no room at
    // 76px for the text, so the grouping survives as a rule instead.
    const expand = await screen.findByRole('button', { name: /expand navigation/i })
    for (const label of SECTION_LABELS) {
      expect(screen.queryByText(label), label).not.toBeInTheDocument()
    }
    const dashboardLink = screen.getByRole('link', { name: 'Dashboard' })
    expect(dashboardLink).toHaveAttribute('title', 'Dashboard')
    expect(screen.getByText('Dashboard')).toHaveClass('hidden')
    expect(screen.getByText('F1 StratLab')).toHaveClass('hidden')

    fireEvent.click(expand)
    expect(useUiStore.getState().railCollapsed).toBe(false)
    expect(screen.getByRole('button', { name: /collapse navigation/i })).toBeInTheDocument()
    for (const label of SECTION_LABELS) {
      expect(screen.getByText(label)).toBeInTheDocument()
    }
    expect(screen.getByText('Dashboard')).not.toHaveClass('hidden')
    expect(screen.getByText('F1 StratLab')).not.toHaveClass('hidden')
  })

  it('compacts at narrow widths without changing the saved desktop rail', async () => {
    let narrow = true
    const media = new EventTarget()
    vi.stubGlobal('matchMedia', () => Object.assign(media, { matches: narrow }))
    useUiStore.setState({ railCollapsed: false })
    const desktopWidth = useUiStore.getState().railWidth
    renderRail()

    await screen.findByRole('button', { name: 'Help' })
    expect(screen.getByRole('navigation', { name: 'Primary' })).toHaveStyle({ width: '76px' })
    expect(screen.queryByRole('button', { name: /expand|collapse navigation/i })).toBeNull()
    expect(screen.queryByRole('separator', { name: 'Resize navigation' })).toBeNull()
    expect(useUiStore.getState().railCollapsed).toBe(false)

    narrow = false
    act(() => media.dispatchEvent(new Event('change')))
    expect(screen.getByRole('navigation', { name: 'Primary' })).toHaveStyle({
      width: `${desktopWidth}px`,
    })
    expect(screen.getByRole('button', { name: 'Collapse navigation' })).toBeVisible()
  })
})
