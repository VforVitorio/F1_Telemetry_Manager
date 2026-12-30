// Chart-view switcher for the Tyres tab: a segmented Tabs control picks one of
// the five tyre-degradation views; "Show all" bypasses the switch and stacks
// every view, each in its own ChartCard. Only the active view (or all five,
// once "Show all" is on) actually builds its ECharts option — the other four
// stay unbuilt until picked, same lazy-render Radix already gives TabsContent.

import { Tabs, TabsContent } from '@/components/Tabs'
import { F1_LIGHT_THEME } from '@/charts/echartsTheme'
import { useChartTheme } from '@/charts/registerEcharts'
import type { RaceRecord } from '@/lib/api/race'
import { TYRE_CHARTS, useRaceStore, type TyreChartKey } from '../store'
import {
  DriverLegend,
  SHOW_ALL_CHART_HEIGHT,
  TyreChart,
  TyreChartControls,
} from './TyreChartPresentation'

export interface TyreChartSwitcherProps {
  /** Frame filtered to the selected drivers (or the whole field if none). */
  rows: RaceRecord[]
  /** Active compound filter (URL-bound) — only the Speed view reads it. */
  compound?: string
}

export function TyreChartSwitcher({ rows, compound }: TyreChartSwitcherProps) {
  const tyreChart = useRaceStore((s) => s.tyreChart)
  const setTyreChart = useRaceStore((s) => s.setTyreChart)
  const tyreShowAll = useRaceStore((s) => s.tyreShowAll)
  const setTyreShowAll = useRaceStore((s) => s.setTyreShowAll)
  // Same theme-name comparison DeltaChart uses (charts/echartsTheme.ts) rather
  // than a second read of the UI store — one source for "which mode is live".
  const chartTheme = useChartTheme()
  const theme = chartTheme === F1_LIGHT_THEME ? 'light' : 'dark'

  return (
    <Tabs value={tyreChart} onValueChange={(value) => setTyreChart(value as TyreChartKey)}>
      <TyreChartControls
        showAll={tyreShowAll}
        onToggleShowAll={() => setTyreShowAll(!tyreShowAll)}
      />

      {tyreShowAll ? (
        <div className="mt-4 flex flex-col gap-4">
          <DriverLegend rows={rows} theme={theme} />
          <div className="grid gap-4 xl:grid-cols-2">
            {TYRE_CHARTS.map((key) => (
              <TyreChart
                key={key}
                rows={rows}
                compound={compound}
                theme={theme}
                chartKey={key}
                height={SHOW_ALL_CHART_HEIGHT}
                showDriverLegend={false}
              />
            ))}
          </div>
        </div>
      ) : (
        TYRE_CHARTS.map((key) => (
          <TabsContent key={key} value={key} className="mt-4">
            <TyreChart rows={rows} compound={compound} theme={theme} chartKey={key} />
          </TabsContent>
        ))
      )}
    </Tabs>
  )
}
