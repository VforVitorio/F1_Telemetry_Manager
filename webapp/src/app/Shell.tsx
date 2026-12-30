import { Outlet, useLocation } from '@tanstack/react-router'
import { lazy, Suspense, useLayoutEffect, useRef, useState } from 'react'
import * as Dialog from '@radix-ui/react-dialog'
import { X } from 'lucide-react'
import { Button } from '@/components/Button'
import { Z } from '@/lib/zIndex'
import { Rail } from './Rail'
import { TourLauncherContext } from './tourLauncher'

const TourContent = lazy(() =>
  import('@/features/onboarding/TourContent').catch(() => ({ default: TourUnavailable })),
)

function TourUnavailable() {
  return (
    <p role="status" className="text-sm text-fg-2">
      The tutorial could not load.
    </p>
  )
}

// Route-enter animation (#33). Scoped via a plain <style> tag rather than
// index.css (off-limits for this scaffold). Deliberately `animation`, not
// `transition`: transitions need a genuine before/after style change to
// interpolate and won't fire on a fresh mount, whereas a CSS `animation`
// plays automatically the moment its element enters the DOM — which is
// exactly what the pathname-keyed remount below produces on every
// navigation. transform/opacity only (baseline-ui), guarded by
// prefers-reduced-motion.
const ROUTE_ENTER_KEYFRAMES = `
@keyframes f1sl-route-enter {
  from { opacity: 0; transform: translateY(6px); }
  to { opacity: 1; transform: translateY(0); }
}
.f1sl-route-enter { animation: f1sl-route-enter 180ms ease-out; }
@media (prefers-reduced-motion: reduce) {
  .f1sl-route-enter { animation: none; }
}
`

/**
 * Root layout: acrylic rail (left, see Rail.tsx) + a routed content plane.
 * Each page owns its own <Header/> (context chips differ per screen), so
 * Shell supplies only the chrome shared by every route. The plane carries
 * the brand hero-glow halo; Card surfaces stay opaque per the acrylic law
 * (Card.tsx), so the halo never bleeds behind data.
 */
export function Shell() {
  const pathname = useLocation({ select: (location) => location.pathname })
  const [tourOpen, setTourOpen] = useState(false)
  const launcherRef = useRef<HTMLButtonElement>(null)
  const helpRef = useRef<HTMLButtonElement>(null)
  const dialogRef = useRef<HTMLDivElement>(null)

  function openTour(launcher: HTMLButtonElement) {
    launcherRef.current = launcher
    setTourOpen(true)
  }

  useLayoutEffect(() => {
    if (!tourOpen) return

    // Inert blocks focus and pointer input, but window-level shortcuts can
    // still receive keyboard events dispatched outside the dialog.
    function blockBackgroundKeys(event: KeyboardEvent) {
      if (event.target instanceof Node && dialogRef.current?.contains(event.target)) return
      event.stopImmediatePropagation()
    }

    window.addEventListener('keydown', blockBackgroundKeys, true)
    return () => window.removeEventListener('keydown', blockBackgroundKeys, true)
  }, [tourOpen])

  return (
    <>
      <div className="flex h-dvh overflow-hidden" inert={tourOpen}>
        <Rail helpRef={helpRef} onHelp={openTour} />
        <div className="flex min-h-0 min-w-0 flex-1 flex-col bg-bg-0 bg-[image:var(--grad-hero)] bg-top bg-no-repeat">
          <div
            key={pathname}
            className="f1sl-route-enter flex min-h-0 flex-1 flex-col gap-6 overflow-y-auto p-3 sm:p-6"
          >
            <TourLauncherContext.Provider value={openTour}>
              <Outlet />
            </TourLauncherContext.Provider>
          </div>
        </div>
        <style>{ROUTE_ENTER_KEYFRAMES}</style>
      </div>
      <Dialog.Root open={tourOpen} onOpenChange={setTourOpen}>
        <Dialog.Portal>
          <Dialog.Overlay className="fixed inset-0 bg-black/60" style={{ zIndex: Z.overlay }} />
          <Dialog.Content
            ref={dialogRef}
            aria-modal="true"
            className="fixed top-1/2 left-1/2 flex max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-5xl -translate-x-1/2 -translate-y-1/2 flex-col overflow-hidden rounded-2xl border border-divider bg-bg-3 p-4 shadow-[var(--shadow-elev)] sm:p-6"
            style={{ zIndex: Z.modal }}
            onPointerDownOutside={(event) => event.preventDefault()}
            onKeyDown={(event) => event.stopPropagation()}
            onCloseAutoFocus={(event) => {
              event.preventDefault()
              launcherRef.current?.focus({ preventScroll: true })
              if (document.activeElement !== launcherRef.current) {
                helpRef.current?.focus({ preventScroll: true })
              }
            }}
          >
            <div className="mb-3 flex shrink-0 items-start justify-between gap-4">
              <div>
                <Dialog.Title className="font-display text-lg text-fg-1">
                  StratLab tutorial
                </Dialog.Title>
                <Dialog.Description className="text-sm text-fg-3">
                  Explore the app with a sample session.
                </Dialog.Description>
              </div>
              <Dialog.Close asChild>
                <Button
                  aria-label="Close tutorial"
                  variant="ghost"
                  size="sm"
                  className="size-8 p-0 motion-reduce:transition-none"
                >
                  <X aria-hidden="true" className="size-4" />
                </Button>
              </Dialog.Close>
            </div>
            <Suspense fallback={<p role="status">Loading tutorial…</p>}>
              <TourContent onClose={() => setTourOpen(false)} />
            </Suspense>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </>
  )
}
