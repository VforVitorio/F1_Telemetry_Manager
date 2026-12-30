import { fireEvent, render, screen, within } from '@testing-library/react'
import { useState } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { TooltipProvider } from '@/components/Tooltip'
import { useChatStore } from '@/features/chat/store'
import { useReplayStore } from '@/features/comparison/store'
import { useDashboardStore } from '@/features/dashboard/store'
import { useSessionsStore } from '@/features/home/sessionsStore'
import { useLabStore } from '@/features/lab/store'
import { useRaceStore } from '@/features/race/store'
import { useStrategyStore } from '@/features/strategy/store'
import { useUiStore } from '@/stores/ui'
import TourContent from './TourContent'

// Only the canvas adapter is stubbed. All six previews still mount their real UI.
vi.mock('@/charts/ReactECharts', () => ({ default: () => null }))

const host = vi.hoisted(() => ({ active: false }))
vi.mock('@/lib/api/chatgptPlan', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api/chatgptPlan')>()),
  get activePlanHost() {
    return host.active
  },
}))

function renderTour() {
  const onClose = vi.fn()
  function Wrapper() {
    const [open, setOpen] = useState(true)
    if (!open) return null
    return (
      <TooltipProvider>
        <TourContent
          onClose={() => {
            onClose()
            setOpen(false)
          }}
        />
      </TooltipProvider>
    )
  }
  return { ...render(<Wrapper />), onClose }
}

function click(name: string) {
  fireEvent.click(screen.getByRole('button', { name }))
}

const stops = [
  { target: 'dashboard', title: 'Dashboard', label: 'Lap times by lap, per driver' },
  { target: 'comparison', title: 'Compare', label: 'Dominance', button: 'Play' },
  { target: 'lab', title: 'Model Lab', label: 'Race pace' },
  { target: 'strategy', title: 'Strategy', label: 'UNDERCUT' },
  { target: 'race', title: 'Race Analysis', label: 'Fuel-adj', button: 'Show all' },
  { target: 'chat', title: 'Chat', label: 'Ask the pit wall', button: /Tyre status/ },
]

afterEach(() => {
  host.active = false
  vi.restoreAllMocks()
})

describe('isolated tutorial', () => {
  it('walks all six stops without requests, storage writes or changes to live stores', () => {
    const fetch = vi.spyOn(globalThis, 'fetch').mockRejectedValue(new Error('Offline'))
    const xhr = vi.spyOn(XMLHttpRequest.prototype, 'send').mockImplementation(() => {
      throw new Error('Offline')
    })
    const write = vi.spyOn(Storage.prototype, 'setItem')
    const remove = vi.spyOn(Storage.prototype, 'removeItem')
    const clear = vi.spyOn(Storage.prototype, 'clear')
    const stores = [
      useUiStore,
      useSessionsStore,
      useDashboardStore,
      useReplayStore,
      useLabStore,
      useStrategyStore,
      useRaceStore,
      useChatStore,
    ]
    const states = stores.map((store) => store.getState())
    const notify = vi.fn()
    const unsubscribe = stores.map((store) => store.subscribe(notify))
    try {
      const { container, onClose } = renderTour()
      expect(screen.getByRole('button', { name: 'Back' })).toHaveAttribute('aria-disabled', 'true')
      click('Back')
      for (const [index, stop] of stops.entries()) {
        expect(screen.getByRole('status')).toHaveTextContent(
          `Step ${index + 1} of 6. ${stop.title}`,
        )
        expect(screen.getByRole('heading', { name: stop.title })).toBeVisible()
        const preview = container.querySelector<HTMLElement>('[inert]')!
        const targets = preview.querySelectorAll<HTMLElement>('[data-tour-anchor]')
        expect(targets).toHaveLength(1)
        expect(targets[0]).toHaveAttribute('data-tour-anchor', stop.target)
        const lesson = container.querySelector('[data-tour-card]')
        expect(lesson).not.toContainElement(targets[0])
        expect(lesson).toContainElement(
          screen.getByRole('button', { name: index === stops.length - 1 ? 'Finish' : 'Next' }),
        )
        if (index === 0) {
          expect(within(preview).getByRole('img', { name: stop.label })).toBeInTheDocument()
        } else {
          expect(within(preview).getByText(stop.label)).toBeInTheDocument()
        }
        // jsdom allows synthetic events in inert containers. Even these must be harmless.
        if (stop.button) fireEvent.click(within(preview).getByRole('button', { name: stop.button }))
        expect(preview).not.toContainElement(screen.getByRole('button', { name: 'Skip' }))
        if (index < stops.length - 1) click('Next')
      }
      expect(screen.getByText(/sends the prompt immediately/)).toBeVisible()
      expect(screen.getByText(/local LM Studio connection status/)).toBeVisible()

      const back = screen.getByRole('button', { name: 'Back' })
      back.focus()
      for (let index = stops.length - 2; index >= 0; index--) {
        click('Back')
        expect(screen.getByRole('status')).toHaveTextContent(
          `Step ${index + 1} of 6. ${stops[index].title}`,
        )
        expect(container.querySelector('[data-tour-anchor]')).toHaveAttribute(
          'data-tour-anchor',
          stops[index].target,
        )
        expect(back).toHaveFocus()
      }
      for (let index = 1; index < stops.length; index++) click('Next')
      click('Finish')
      expect(onClose).toHaveBeenCalledOnce()
      expect(screen.queryByRole('status')).not.toBeInTheDocument()
      expect(fetch).not.toHaveBeenCalled()
      expect(xhr).not.toHaveBeenCalled()
      expect(write).not.toHaveBeenCalled()
      expect(remove).not.toHaveBeenCalled()
      expect(clear).not.toHaveBeenCalled()
      expect(notify).not.toHaveBeenCalled()
      stores.forEach((store, index) => expect(store.getState()).toBe(states[index]))
    } finally {
      unsubscribe.forEach((stop) => stop())
    }
  })

  it('explains the plan prerequisite on the active host and restarts after Skip', () => {
    host.active = true
    const { onClose, unmount } = renderTour()
    for (let index = 1; index < stops.length; index++) click('Next')
    expect(screen.getByText(/choose an authorized account and model/)).toBeVisible()
    click('Skip')
    expect(onClose).toHaveBeenCalledOnce()
    unmount()

    renderTour()
    expect(screen.getByRole('status')).toHaveTextContent('Step 1 of 6. Dashboard')
  })
})
