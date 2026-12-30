import { useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'

function isRendered(anchor: HTMLElement) {
  const { width, height } = anchor.getBoundingClientRect()
  return (
    width > 0 &&
    height > 0 &&
    (anchor.checkVisibility?.({ checkOpacity: true, checkVisibilityCSS: true }) ??
      getComputedStyle(anchor).visibility === 'visible')
  )
}

function revealInPreview(preview: HTMLElement, anchor: HTMLElement) {
  const viewport = preview.getBoundingClientRect()
  const bounds = anchor.getBoundingClientRect()
  const padding = getComputedStyle(preview)
  const top = viewport.top + preview.clientTop + (parseFloat(padding.paddingTop) || 0)
  const left = viewport.left + preview.clientLeft + (parseFloat(padding.paddingLeft) || 0)
  const bottom = viewport.bottom - preview.clientTop - (parseFloat(padding.paddingBottom) || 0)
  const right = viewport.right - preview.clientLeft - (parseFloat(padding.paddingRight) || 0)
  if (bounds.top < top || bounds.height > bottom - top) {
    preview.scrollTop += bounds.top - top
  } else if (bounds.bottom > bottom) {
    preview.scrollTop += bounds.bottom - bottom
  }
  if (bounds.left < left || bounds.width > right - left) {
    preview.scrollLeft += bounds.left - left
  } else if (bounds.right > right) {
    preview.scrollLeft += bounds.right - right
  }
}

/** Place the ring inside the current anchor so CSS follows its real box. */
export function TourSpotlight({ step, children }: { step: string; children: ReactNode }) {
  const previewRef = useRef<HTMLDivElement>(null)
  const [target, setTarget] = useState<HTMLElement | null>(null)

  useLayoutEffect(() => {
    const preview = previewRef.current!
    let anchor: HTMLElement | null = null
    let visibility: IntersectionObserver | undefined
    const observed = new Set<HTMLElement>()
    const sizes = new ResizeObserver(resolve)

    function resolve() {
      const candidates = Array.from(
        preview.querySelectorAll<HTMLElement>('[data-tour-anchor]'),
      ).filter((element) => element.dataset.tourAnchor === step)
      for (const element of observed) {
        if (candidates.includes(element)) continue
        sizes.unobserve(element)
        observed.delete(element)
      }
      for (const element of candidates) {
        if (observed.has(element)) continue
        sizes.observe(element)
        observed.add(element)
      }

      const rendered = candidates.filter(isRendered)
      const next = rendered.length === 1 ? rendered[0] : null
      if (next === anchor) return

      visibility?.disconnect()
      visibility?.takeRecords()
      anchor = next
      setTarget(null)
      if (anchor) {
        visibility ??= new IntersectionObserver(
          (entries) => {
            const entry = entries.findLast((entry) => entry.target === anchor)
            if (entry) setTarget(entry.isIntersecting ? anchor : null)
          },
          { root: preview },
        )
        revealInPreview(preview, anchor)
        visibility.observe(anchor)
      }
    }

    const mutations = new MutationObserver(resolve)
    mutations.observe(preview, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ['class', 'style', 'hidden', 'data-tour-anchor'],
    })
    sizes.observe(preview)
    resolve()

    return () => {
      visibility?.disconnect()
      visibility?.takeRecords()
      sizes.disconnect()
      mutations.disconnect()
    }
  }, [step])

  useLayoutEffect(() => {
    if (!target) return
    target.dataset.tourTarget = step
    return () => target.removeAttribute('data-tour-target')
  }, [step, target])

  return (
    <div
      ref={previewRef}
      role="region"
      tabIndex={0}
      aria-label="Static example · Bahrain 2025"
      className={`tour-preview tour-preview--${step} rounded-xl border border-hairline bg-bg-2 p-3 focus-visible:outline-2 focus-visible:outline-accent`}
    >
      <div inert>{children}</div>
      {target && createPortal(<span data-tour-ring aria-hidden="true" />, target)}
    </div>
  )
}
