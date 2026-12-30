import { useState, type ReactNode } from 'react'
import { F1_LIGHT_THEME, F1_THEME } from '@/charts/echartsTheme'
import { Button } from '@/components/Button'
import { Card } from '@/components/Card'
import { Tabs, TabsContent } from '@/components/Tabs'
import { ExamplePrompts } from '@/features/chat/components/ExamplePrompts'
import { ReplayTransport } from '@/features/comparison/replay/ReplayTransport'
import { LapChartPlot } from '@/features/dashboard/components/LapChart'
import { ModelRail } from '@/features/lab/components/ModelRail'
import { TyreChart, TyreChartControls } from '@/features/race/components/TyreChartPresentation'
import { DecisionHeadline } from '@/features/strategy/components/DecisionBanner'
import { activePlanHost } from '@/lib/api/chatgptPlan'
import {
  doNothing,
  SAMPLE_CLOCK,
  SAMPLE_DRIVERS,
  SAMPLE_LAP_STATE,
  SAMPLE_LAPS,
  SAMPLE_MODELS,
  SAMPLE_PROMPTS,
  SAMPLE_REPLAY,
  SAMPLE_SELECTED_LAPS,
  SAMPLE_TYRE_ROWS,
  SAMPLE_YEAR,
} from './fixtures'

const NO_MODEL_RUNS = new Set<never>()

function TourTarget({ name, children }: { name: string; children: ReactNode }) {
  return <div data-tour-target={name}>{children}</div>
}

const STEPS = [
  {
    id: 'dashboard',
    name: 'Dashboard',
    lesson: 'Select a point on the Lap Chart to load telemetry for that driver and lap.',
  },
  {
    id: 'comparison',
    name: 'Compare',
    lesson:
      'Choose two drivers and select Compare to load a replay of their fastest laps. Use Play, the scrubber or the speed controls to review them.',
  },
  {
    id: 'lab',
    name: 'Model Lab',
    lesson:
      'Choose a model such as Race pace or Tyre degradation, then set the context for its run.',
  },
  {
    id: 'strategy',
    name: 'Strategy',
    lesson:
      'Read the recommended action first, then check the pace instruction, pit plan and self-assessed confidence. Strategy uses 2025 sessions.',
  },
  {
    id: 'race',
    name: 'Race Analysis',
    lesson:
      'Open Tyres and switch between views to see how lap time and speed change as tyres age.',
  },
  {
    id: 'chat',
    name: 'Chat',
    lesson: 'In live Chat, choosing an example sends the prompt immediately.',
  },
] as const

function TourPreview({ step }: { step: (typeof STEPS)[number]['id'] }) {
  const theme = document.documentElement.dataset.theme === 'light' ? 'light' : 'dark'

  switch (step) {
    case 'dashboard':
      return (
        <TourTarget name={step}>
          <LapChartPlot
            laps={SAMPLE_LAPS}
            drivers={SAMPLE_DRIVERS}
            year={SAMPLE_YEAR}
            selectedLaps={SAMPLE_SELECTED_LAPS}
            chartTheme={theme === 'light' ? F1_LIGHT_THEME : F1_THEME}
            height={230}
            animate={false}
          />
        </TourTarget>
      )
    case 'comparison':
      return (
        <TourTarget name={step}>
          <ReplayTransport
            model={SAMPLE_REPLAY}
            clock={SAMPLE_CLOCK}
            status="paused"
            speed={1}
            onSpeedChange={doNothing}
            loop={false}
            onToggleLoop={doNothing}
            trackMode="dominance"
            onTrackModeChange={doNothing}
            onShareMoment={doNothing}
          />
        </TourTarget>
      )
    case 'lab':
      return (
        <TourTarget name={step}>
          <ModelRail
            models={SAMPLE_MODELS}
            active="pace"
            onSelect={doNothing}
            doneIds={NO_MODEL_RUNS}
          />
        </TourTarget>
      )
    case 'strategy':
      return (
        <TourTarget name={step}>
          <Card>
            <DecisionHeadline
              result={{
                action: 'UNDERCUT',
                confidence: 0.72,
                pace_mode: 'PUSH',
                target_lap_time_s: 98.3,
                risk_posture: 'BALANCED',
                pit_lap_target: 31,
                compound_next: 'HARD',
                undercut_target: 'LEC',
              }}
              lapState={SAMPLE_LAP_STATE}
              rival="LEC"
            />
          </Card>
        </TourTarget>
      )
    case 'race':
      return (
        <Tabs value="fuelAdj" onValueChange={doNothing}>
          <TourTarget name={step}>
            <TyreChartControls showAll={false} onToggleShowAll={doNothing} />
          </TourTarget>
          <TabsContent value="fuelAdj" className="mt-3">
            <TyreChart
              chartKey="fuelAdj"
              rows={SAMPLE_TYRE_ROWS}
              compound={undefined}
              theme={theme}
              height={190}
              animate={false}
              maximizable={false}
            />
          </TabsContent>
        </Tabs>
      )
    case 'chat':
      return (
        <TourTarget name={step}>
          <ExamplePrompts prompts={SAMPLE_PROMPTS} onSelect={doNothing} />
        </TourTarget>
      )
  }
}

/** The six-stop tutorial body. The caller owns the dialog and its lifetime. */
export default function TourContent({ onClose }: { onClose: () => void }) {
  const [stepIndex, setStepIndex] = useState(0)
  const step = STEPS[stepIndex]
  const isFirst = stepIndex === 0
  const isLast = stepIndex === STEPS.length - 1

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <div className="flex flex-col gap-2">
        <p role="status" aria-atomic="true" className="font-mono text-xs text-fg-3">
          Step {stepIndex + 1} of {STEPS.length}
          <span className="sr-only">. {step.name}</span>
        </p>
        <h3 className="font-display text-lg font-semibold text-fg-1">{step.name}</h3>
        <p className="text-sm text-fg-2">{step.lesson}</p>
        {step.id === 'chat' && (
          <p className="text-sm text-fg-2">
            {activePlanHost
              ? 'Open ChatGPT plan and choose an authorized account and model before using Chat on this host.'
              : 'Check the LLM online or LLM offline badge in Chat for the local LM Studio connection status.'}
          </p>
        )}
      </div>

      <div className="min-w-0">
        <p className="mb-2 text-xs text-fg-3">Static example · Bahrain 2025</p>
        <div
          key={step.id}
          inert
          className="overflow-x-auto rounded-xl border border-hairline bg-bg-2 p-3"
        >
          <TourPreview step={step.id} />
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2">
        <Button variant="ghost" onClick={onClose}>
          Skip
        </Button>
        <div className="flex gap-2">
          <Button
            variant="ghost"
            aria-disabled={isFirst}
            className={isFirst ? 'opacity-50' : undefined}
            onClick={() => setStepIndex((index) => Math.max(0, index - 1))}
          >
            Back
          </Button>
          <Button
            onClick={
              isLast
                ? onClose
                : () => setStepIndex((index) => Math.min(STEPS.length - 1, index + 1))
            }
          >
            {isLast ? 'Finish' : 'Next'}
          </Button>
        </div>
      </div>
    </div>
  )
}
