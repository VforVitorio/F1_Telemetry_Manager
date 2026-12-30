import { act, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { TourSpotlight } from './TourSpotlight'

describe('tour spotlight', () => {
  let intersection: (target: HTMLElement, isIntersecting: boolean) => void
  let resize: () => void
  let observeIntersection: ReturnType<typeof vi.fn>
  let height: number

  beforeEach(() => {
    height = 40
    observeIntersection = vi.fn()
    vi.stubGlobal(
      'IntersectionObserver',
      class {
        constructor(
          callback: (
            entries: Pick<IntersectionObserverEntry, 'target' | 'isIntersecting'>[],
          ) => void,
        ) {
          intersection = (target, isIntersecting) => {
            act(() => callback([{ target, isIntersecting }]))
          }
        }
        observe = observeIntersection
        disconnect() {}
        takeRecords() {
          return []
        }
      },
    )
    vi.stubGlobal(
      'ResizeObserver',
      class {
        constructor(callback: () => void) {
          resize = () => act(callback)
        }
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    )
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: HTMLElement,
    ) {
      if (this.dataset.tourAnchor) {
        return new DOMRect(12, Number(this.dataset.top ?? 12), 160, height)
      }
      return new DOMRect(0, 0, 300, 180)
    })
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('only marks the current rendered anchor and clears on a visible duplicate or absent target', async () => {
    function preview({ duplicate = false, missing = false } = {}) {
      return (
        <>
          <div data-tour-anchor="strategy">Outside preview</div>
          <TourSpotlight step="strategy">
            {!missing && <div data-tour-anchor="strategy">Decision</div>}
            <div
              data-tour-anchor="strategy"
              style={{ visibility: duplicate ? 'visible' : 'hidden' }}
            >
              Duplicate
            </div>
            <div data-tour-anchor="lab">Other step</div>
          </TourSpotlight>
        </>
      )
    }

    const { container, rerender } = render(preview())
    const decision = screen.getByText('Decision')
    expect(observeIntersection).toHaveBeenCalledExactlyOnceWith(decision)
    intersection(decision, true)
    expect(decision).toHaveAttribute('data-tour-target', 'strategy')
    expect(decision.querySelector('[data-tour-ring]')).toBeInTheDocument()
    expect(container.querySelectorAll('[data-tour-target]')).toHaveLength(1)

    await act(async () => rerender(preview({ duplicate: true })))
    expect(container.querySelector('[data-tour-ring]')).toBeNull()
    expect(container.querySelector('[data-tour-target]')).toBeNull()
    intersection(decision, true)
    expect(container.querySelector('[data-tour-ring]')).toBeNull()

    await act(async () => rerender(preview({ missing: true })))
    expect(container.querySelector('[data-tour-ring]')).toBeNull()
  })

  it('waits for a delayed layout, reveals it within the preview, and tracks viewport clipping', () => {
    height = 0
    const { container } = render(
      <div data-testid="outer-scroll">
        <TourSpotlight step="chat">
          <div style={{ overflow: 'auto' }}>
            <div data-tour-anchor="chat" data-top="210">
              Prompts
            </div>
          </div>
        </TourSpotlight>
      </div>,
    )
    const preview = screen.getByRole('region')
    const outer = screen.getByTestId('outer-scroll')
    const prompts = screen.getByText('Prompts')
    outer.scrollTop = 90
    expect(container.querySelector('[data-tour-ring]')).toBeNull()
    expect(observeIntersection).not.toHaveBeenCalled()

    height = 40
    resize()
    expect(preview.scrollTop).toBe(70)
    expect(outer.scrollTop).toBe(90)
    expect(observeIntersection).toHaveBeenCalledExactlyOnceWith(prompts)

    intersection(prompts, true)
    expect(prompts.querySelector('[data-tour-ring]')).toBeInTheDocument()
    intersection(prompts, false)
    expect(container.querySelector('[data-tour-ring]')).toBeNull()
    intersection(prompts, true)
    expect(prompts.querySelector('[data-tour-ring]')).toBeInTheDocument()
  })
})
