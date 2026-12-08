import { graphic, init, use } from 'echarts/core'
import { BarChart, CandlestickChart, LineChart } from 'echarts/charts'
import {
  AxisPointerComponent, DataZoomComponent, GridComponent, LegendComponent,
  LegendScrollComponent, MarkLineComponent, TooltipComponent,
} from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'

// Keep the renderer and chart types shared by lazy workspaces, without bundling unused charts.
use([
  BarChart, CandlestickChart, LineChart, AxisPointerComponent, DataZoomComponent,
  GridComponent, LegendComponent, LegendScrollComponent, MarkLineComponent,
  TooltipComponent, CanvasRenderer,
])

export { graphic, init }
export type { ECharts } from 'echarts/core'
export type { EChartsOption } from 'echarts'
