import * as echarts from 'echarts/core'
import ReactEChartsCore from 'echarts-for-react/esm/core'
import type { ComponentProps } from 'react'

type ChartProps = Omit<ComponentProps<typeof ReactEChartsCore>, 'echarts'>

export default function ReactECharts(props: ChartProps) {
  return <ReactEChartsCore {...props} echarts={echarts} />
}
