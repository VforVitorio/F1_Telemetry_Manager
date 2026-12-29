import { BarChart, CustomChart, GaugeChart, LineChart, ScatterChart } from 'echarts/charts'
import {
  AxisPointerComponent,
  GridComponent,
  LegendComponent,
  MarkAreaComponent,
  MarkLineComponent,
  MarkPointComponent,
  ToolboxComponent,
  TooltipComponent,
} from 'echarts/components'
import { registerTheme, use as registerModules } from 'echarts/core'
import { LegacyGridContainLabel } from 'echarts/features'
import { CanvasRenderer } from 'echarts/renderers'
import { useUiStore } from '@/stores/ui'
import { buildEchartsTheme, F1_LIGHT_THEME, F1_THEME } from './echartsTheme'

let registered = false

/** Register the chart modules and both F1 themes before mounting a chart. */
export function registerF1Theme(): void {
  if (registered) return
  registerModules([
    CanvasRenderer,
    LineChart,
    ScatterChart,
    BarChart,
    GaugeChart,
    CustomChart,
    GridComponent,
    LegacyGridContainLabel,
    TooltipComponent,
    AxisPointerComponent,
    LegendComponent,
    MarkAreaComponent,
    MarkLineComponent,
    MarkPointComponent,
    // The toolbox installs select dataZoom for box zoom.
    ToolboxComponent,
  ])
  registerTheme(F1_THEME, buildEchartsTheme('dark'))
  registerTheme(F1_LIGHT_THEME, buildEchartsTheme('light'))
  registered = true
}

/** The registered ECharts theme name matching the app's current light/dark
 *  theme (`stores/ui.ts`), so every chart follows the header toggle. Callers
 *  key their `<ReactECharts>` on this value to force a remount on toggle —
 *  ECharts doesn't hot-swap a theme on an already-mounted instance. */
export function useChartTheme(): string {
  const theme = useUiStore((state) => state.theme)
  return theme === 'light' ? F1_LIGHT_THEME : F1_THEME
}
