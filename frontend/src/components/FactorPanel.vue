<script setup lang="ts">
import { chartInk, onChartThemeChange } from '../chartTheme'
import * as echarts from '../charts'
import { computed, nextTick, onActivated, onBeforeUnmount, onDeactivated, onMounted, ref, watch } from 'vue'
import { api } from '../api'
import MetricHelp from './MetricHelp.vue'
import ResearchCommentary from './ResearchCommentary.vue'
import type {
  FactorIcPoint,
  FactorMeta,
  FactorQuantile,
  FactorRequest,
  FactorResultItem,
  FactorRunResult,
  FactorRunSummary,
  FactorSpec,
} from '../types'

interface RankedFactor extends FactorResultItem {
  rank: number
}

type ResultSortKey =
  | 'rank'
  | 'name'
  | 'category'
  | 'params'
  | 'coverage'
  | 'ic_mean'
  | 'icir'
  | 't_stat'
  | 'positive_ratio'
  | 'spread_pct'

interface TooltipParam {
  dataIndex?: number
}

interface AxisExtent {
  min: number
  max: number
}

const root = ref<HTMLElement | null>(null)
const resultHead = ref<HTMLElement | null>(null)
const icEl = ref<HTMLDivElement | null>(null)
const quantEl = ref<HTMLDivElement | null>(null)

const meta = ref<FactorMeta | null>(null)
const startDate = ref('')
const endDate = ref('')
const source = ref('all')
const preset = ref('')
const selectedFactors = ref<string[]>([])
const autoParams = ref(true)
const rebalance = ref(20)
const horizon = ref(20)

const sourceChoices = [
  { value: 'all', label: '全部因子（含导入，较慢）' },
  { value: 'panel', label: '面板 + 自动挖掘' },
  { value: 'alpha158', label: 'Alpha158' },
  { value: 'academic', label: '学术因子' },
  { value: 'gtja', label: 'GTJA191' },
  { value: 'fundamental', label: '基本面 / 事件' },
]

const loading = ref(false)
const loadingText = ref('')
const error = ref('')
const result = ref<FactorRunResult | null>(null)
const runs = ref<FactorRunSummary[]>([])
const selectedName = ref<string | null>(null)
const category = ref('')
const resultSortKey = ref<ResultSortKey | ''>('')
const resultSortDir = ref<'asc' | 'desc'>('desc')
const elapsedMs = ref<number | null>(null)

let icChart: echarts.ECharts | null = null
let quantChart: echarts.ECharts | null = null
let observer: ResizeObserver | null = null

const rebalanceChoices = computed<number[]>(
  () => meta.value?.limits.rebalance ?? [5, 10, 20, 60],
)
const horizons = computed<number[]>(() => meta.value?.limits.horizons ?? [5, 10, 20, 60])
const sourceFactors = computed(() => {
  const items = meta.value?.factors ?? []
  if (source.value === 'panel') {
    return items.filter(
      (item) => (item.source ?? 'panel') === 'panel' || item.source === 'zoo',
    )
  }
  if (source.value === 'all') return items
  return items.filter((item) => item.source === source.value)
})
const presetChoices = computed(() => {
  const categories = new Set(sourceFactors.value.map((item) => item.category))
  return Object.entries(meta.value?.defaults_by_category ?? {})
    .filter(([category]) => categories.has(category))
    .map(([category, value]) => ({ category, ...value }))
})
const availableFactors = computed(() => {
  let items = sourceFactors.value
  if (preset.value) items = items.filter((item) => item.category === preset.value)
  return items
})
const factorTotal = computed(() => {
  if (selectedFactors.value.length) return selectedFactors.value.length
  return availableFactors.value.length || 37
})

const factorNotes = computed<Record<string, string>>(() => {
  const notes: Record<string, string> = {}
  for (const item of meta.value?.factors ?? []) notes[item.name] = item.note
  return notes
})

const rankedFactors = computed<RankedFactor[]>(() =>
  (result.value?.factors ?? []).map((item, index) => ({ ...item, rank: index + 1 })),
)

const categories = computed<Array<{ name: string; count: number }>>(() => {
  const counts = new Map<string, number>()
  for (const item of result.value?.factors ?? []) {
    counts.set(item.category, (counts.get(item.category) ?? 0) + 1)
  }
  return Array.from(counts, ([name, count]) => ({ name, count }))
})

function resultSortValue(item: RankedFactor, key: ResultSortKey): string | number | null {
  if (key === 'name') return item.label || item.name
  if (key === 'category') return item.category
  if (key === 'params') return (item.rebalance ?? 0) * 1000 + item.horizon
  const value = item[key]
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function toggleResultSort(key: ResultSortKey) {
  if (resultSortKey.value === key) {
    resultSortDir.value = resultSortDir.value === 'asc' ? 'desc' : 'asc'
  } else {
    resultSortKey.value = key
    resultSortDir.value = key === 'name' || key === 'category' ? 'asc' : 'desc'
  }
}

function resultSortMark(key: ResultSortKey): string {
  if (resultSortKey.value !== key) return ''
  return resultSortDir.value === 'asc' ? ' ↑' : ' ↓'
}

const visibleFactors = computed<RankedFactor[]>(() => {
  const filtered = category.value
    ? rankedFactors.value.filter((item) => item.category === category.value)
    : [...rankedFactors.value]
  if (!resultSortKey.value) return filtered
  return filtered.sort((left, right) => {
    const a = resultSortValue(left, resultSortKey.value as ResultSortKey)
    const b = resultSortValue(right, resultSortKey.value as ResultSortKey)
    if (a === null && b === null) return 0
    if (a === null) return 1
    if (b === null) return -1
    const base = typeof a === 'string' && typeof b === 'string'
      ? a.localeCompare(b, 'zh-CN')
      : Number(a) - Number(b)
    return resultSortDir.value === 'asc' ? base : -base
  })
})

const selectedFactor = computed<FactorResultItem | null>(() => {
  const name = selectedName.value
  if (!name) return null
  return result.value?.factors.find((item) => item.name === name) ?? null
})

const elapsedText = computed<string>(() => {
  if (elapsedMs.value === null) return ''
  return (elapsedMs.value / 1000).toFixed(1)
})

function messageOf(exc: unknown) {
  return exc instanceof Error ? exc.message : String(exc)
}

function shiftYears(iso: string, years: number): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso)
  if (!match) return iso
  const shifted = new Date(
    Date.UTC(Number(match[1]) - years, Number(match[2]) - 1, Number(match[3])),
  )
  return shifted.toISOString().slice(0, 10)
}

function tone(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value) || value === 0) return 'flat'
  return value > 0 ? 'up' : 'down'
}

function num(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return value.toFixed(digits)
}

function signed(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return `${value > 0 ? '+' : ''}${value.toFixed(digits)}`
}

function covPct(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  const pct = value * 100
  return `${pct >= 99.95 ? Math.round(pct) : pct.toFixed(1)}%`
}

function sharePct(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return `${value.toFixed(digits)}%`
}

function spreadText(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return `${value > 0 ? '+' : ''}${value.toFixed(2)} 个百分点`
}

function avgNames(quantiles: FactorQuantile[]): string {
  if (!quantiles.length) return '—'
  const total = quantiles.reduce((sum, item) => sum + item.avg_names, 0)
  return (total / quantiles.length).toFixed(0)
}

function fmtTime(value: string | null | undefined): string {
  if (!value) return ''
  const date = new Date(value)
  return Number.isNaN(date.getTime())
    ? value
    : date.toLocaleString('zh-CN', { hour12: false })
}

function factorNote(name: string): string {
  return factorNotes.value[name] ?? ''
}

function rowTitle(item: FactorResultItem): string {
  if (!item.usable) return `覆盖率 ${covPct(item.coverage)}，样本过窄`
  const note = factorNote(item.name)
  return note ? `${item.expected}｜${note}` : item.expected
}

function observedText(item: FactorResultItem): string {
  if (!Number.isFinite(item.ic_mean) || item.ic_mean === 0) return '实测无明显相关'
  return item.ic_mean > 0 ? '实测正相关' : '实测负相关'
}

function alignText(item: FactorResultItem): string {
  if (item.direction === 0 || item.aligned === null) return '无先验方向'
  return item.aligned ? '与先验一致' : '与先验相反'
}

function alignTone(item: FactorResultItem): string {
  if (item.direction === 0 || item.aligned === null) return 'flat'
  return item.aligned ? 'align-ok' : 'align-bad'
}

function applyPreset() {
  const found = presetChoices.value.find((item) => item.category === preset.value)
  if (!found) return
  selectedFactors.value = []
  rebalance.value = found.rebalance
  horizon.value = found.horizon
  clearResult()
}

function clearSelectedFactors() {
  selectedFactors.value = []
  onFactorsChange()
}

function onFactorsChange() {
  if (selectedFactors.value.length === 1) {
    const item = meta.value?.factors.find((factor) => factor.name === selectedFactors.value[0])
    if (item?.recommended) {
      rebalance.value = item.recommended.rebalance
      horizon.value = item.recommended.horizon
    }
  }
  clearResult()
}

function buildRequest(): FactorRequest {
  const payload: FactorRequest = {
    source: source.value,
    rebalance: rebalance.value,
    horizon: horizon.value,
    auto_params: autoParams.value,
  }
  if (selectedFactors.value.length) {
    payload.factors = [...selectedFactors.value]
  } else if (preset.value) {
    payload.category = preset.value
  }
  if (startDate.value) payload.start = startDate.value
  if (endDate.value) payload.end = endDate.value
  return payload
}

function onSourceChange() {
  preset.value = ''
  selectedFactors.value = []
  clearResult()
}

function disposeCharts() {
  observer?.disconnect()
  observer = null
  icChart?.dispose()
  icChart = null
  quantChart?.dispose()
  quantChart = null
}

function observeResize(el: HTMLElement) {
  if (!observer) {
    observer = new ResizeObserver(() => {
      icChart?.resize()
      quantChart?.resize()
    })
  }
  observer.observe(el)
}

function renderIcChart(points: FactorIcPoint[]) {
  const el = icEl.value
  if (!el || !points.length) {
    icChart?.dispose()
    icChart = null
    return
  }
  // A cleared result removes the container: never draw into a detached node.
  if (icChart && icChart.getDom() !== el) {
    icChart.dispose()
    icChart = null
  }
  if (!icChart) icChart = echarts.init(el, undefined, { renderer: 'canvas' })
  icChart.setOption(
    {
      backgroundColor: 'transparent',
      animation: false,
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'shadow', shadowStyle: { color: 'rgba(255,255,255,0.04)' } },
        backgroundColor: chartInk('--panel', 'rgba(15,21,29,0.96)'),
        borderColor: chartInk('--border', '#223041'),
        textStyle: { color: chartInk('--text', '#e8eef6'), fontSize: 12 },
        valueFormatter: (value: unknown) =>
          typeof value === 'number' ? value.toFixed(4) : '—',
      },
      grid: { left: 46, right: 14, top: 14, bottom: 30 },
      xAxis: {
        type: 'category',
        data: points.map((item) => item.date),
        axisLine: { lineStyle: { color: chartInk('--border', '#223041') } },
        axisLabel: {
          color: chartInk('--muted', '#8fa0b5'),
          fontSize: 10,
          formatter: (value: string) => String(value).slice(2),
        },
        splitLine: { show: false },
      },
      yAxis: {
        type: 'value',
        // Keep the zero axis in range so the markLine stays visible whichever
        // way the IC leans.
        min: (extent: AxisExtent) => Math.min(0, extent.min),
        max: (extent: AxisExtent) => Math.max(0, extent.max),
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { color: chartInk('--muted', '#8fa0b5'), fontSize: 10 },
        splitLine: { lineStyle: { color: chartInk('--border-soft', 'rgba(34,48,65,0.55)') } },
      },
      series: [
        {
          name: 'IC',
          type: 'bar',
          barMaxWidth: 22,
          data: points.map((item) => ({
            value: item.ic,
            itemStyle: { color: item.ic >= 0 ? chartInk('--up', '#ff5d5d') : chartInk('--down', '#23c483') },
          })),
          markLine: {
            silent: true,
            symbol: 'none',
            label: { show: false },
            lineStyle: { color: chartInk('--muted', '#8fa0b5'), type: 'dashed', width: 1 },
            data: [{ yAxis: 0 }],
          },
        },
      ],
    },
    true,
  )
  observeResize(el)
}

function quantileTip(params: unknown): string {
  const list = Array.isArray(params) ? params : [params]
  const first = list[0] as TooltipParam | undefined
  const index = first?.dataIndex
  const item = selectedFactor.value
  if (index === undefined || !item) return ''
  const quantile = item.quantiles[index]
  if (!quantile) return ''
  return [
    `Q${quantile.q}`,
    `平均前瞻收益 ${signed(quantile.mean_pct, 2)}%`,
    `中位 ${signed(quantile.median_pct, 2)}%`,
    `平均 ${quantile.avg_names.toFixed(0)} 只 · ${quantile.periods} 期`,
  ].join('<br/>')
}

function renderQuantChart(quantiles: FactorQuantile[]) {
  const el = quantEl.value
  if (!el || !quantiles.length) {
    quantChart?.dispose()
    quantChart = null
    return
  }
  if (quantChart && quantChart.getDom() !== el) {
    quantChart.dispose()
    quantChart = null
  }
  if (!quantChart) quantChart = echarts.init(el, undefined, { renderer: 'canvas' })
  quantChart.setOption(
    {
      backgroundColor: 'transparent',
      animation: false,
      tooltip: {
        trigger: 'item',
        backgroundColor: chartInk('--panel', 'rgba(15,21,29,0.96)'),
        borderColor: chartInk('--border', '#223041'),
        textStyle: { color: chartInk('--text', '#e8eef6'), fontSize: 12 },
        formatter: quantileTip,
      },
      grid: { left: 52, right: 16, top: 14, bottom: 30 },
      xAxis: {
        type: 'category',
        data: quantiles.map((item) => `Q${item.q}`),
        axisLine: { lineStyle: { color: chartInk('--border', '#223041') } },
        axisLabel: { color: chartInk('--muted', '#8fa0b5'), fontSize: 11 },
        splitLine: { show: false },
      },
      yAxis: {
        type: 'value',
        // Bars read from a zero baseline: never crop the axis around the data.
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: {
          color: chartInk('--muted', '#8fa0b5'),
          fontSize: 10,
          formatter: (value: number) => `${value}%`,
        },
        splitLine: { lineStyle: { color: chartInk('--border-soft', 'rgba(34,48,65,0.55)') } },
      },
      series: [
        {
          name: '平均前瞻收益',
          type: 'bar',
          barMaxWidth: 46,
          data: quantiles.map((item) => ({
            value: item.mean_pct,
            itemStyle: { color: item.mean_pct >= 0 ? chartInk('--up', '#ff5d5d') : chartInk('--down', '#23c483') },
          })),
        },
      ],
    },
    true,
  )
  observeResize(el)
}

function renderCharts() {
  const factor = selectedFactor.value
  if (!factor) {
    disposeCharts()
    return
  }
  renderIcChart(factor.ic_series)
  renderQuantChart(factor.quantiles)
}

async function loadMeta() {
  try {
    const data = await api.factorLibrary()
    meta.value = data
    // A history run opened while meta was still loading owns the controls.
    if (result.value) return
    rebalance.value = data.defaults.rebalance
    horizon.value = data.defaults.horizon
    if (data.panel.end) {
      endDate.value = data.panel.end
      startDate.value = shiftYears(data.panel.end, data.defaults.start_years || 3)
    }
  } catch (exc) {
    error.value = `因子库加载失败：${messageOf(exc)}`
  }
}

async function loadRuns() {
  try {
    const data = await api.factorRuns(5)
    runs.value = data.runs
  } catch {
    /* history is optional: the form still works without it */
  }
}

function syncControls(config: FactorSpec) {
  startDate.value = config.start
  endDate.value = config.end
  autoParams.value = Boolean(config.auto_params)
  if (!config.auto_params) {
    rebalance.value = config.rebalance
    horizon.value = config.horizon
  }
}

function clearResult() {
  result.value = null
  selectedName.value = null
  category.value = ''
  disposeCharts()
}

async function applyResult(data: FactorRunResult) {
  result.value = data
  category.value = ''
  selectedName.value = data.factors[0]?.name ?? null
  await nextTick()
  renderCharts()
  resultHead.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

async function run() {
  if (loading.value) return
  loading.value = true
  loadingText.value = '评估中：逐截面计算秩相关与分层…'
  error.value = ''
  elapsedMs.value = null
  clearResult()
  const startedAt = Date.now()
  try {
    const data = await api.factorRun(buildRequest())
    elapsedMs.value = Date.now() - startedAt
    await applyResult(data)
    await loadRuns()
  } catch (exc) {
    error.value = messageOf(exc)
  } finally {
    loading.value = false
    loadingText.value = ''
  }
}

async function loadRun(id: number) {
  if (loading.value) return
  loading.value = true
  loadingText.value = `读取历史评估 #${id}…`
  error.value = ''
  elapsedMs.value = null
  try {
    const data = await api.factorRunDetail(id)
    syncControls(data.config)
    await applyResult(data)
  } catch (exc) {
    error.value = `读取历史评估失败：${messageOf(exc)}`
  } finally {
    loading.value = false
    loadingText.value = ''
  }
}

function selectFactor(name: string) {
  selectedName.value = name
}

watch(selectedFactor, async () => {
  await nextTick()
  renderCharts()
})

onMounted(() => {
  void loadMeta()
  void loadRuns()
})

onBeforeUnmount(() => {
  disposeCharts()
})
onDeactivated(() => {
  disposeCharts()
})
onActivated(() => {
  void nextTick(renderCharts)
})

onChartThemeChange(() => {
  if (icChart || quantChart) renderCharts()
})
</script>

<template>
  <section ref="root" class="panel card factor-panel">
    <div class="research-head">
      <div>
        <h3 style="margin: 0">因子评估</h3>
        <div class="sub-meta" style="margin-top: 4px">
          在真实面板上算 IC/ICIR 与分层收益，看哪个信号真的能区分未来涨跌
          <span v-if="meta?.panel.end">
            （数据区间 {{ meta.panel.start }} 至 {{ meta.panel.end }}）
          </span>
        </div>
      </div>
      <div style="display: flex; align-items: center; gap: 8px">
        <button class="btn ghost" :disabled="loading" @click="loadRuns">刷新历史</button>
        <button class="btn" :disabled="loading" @click="run">
          {{ loading ? '评估中…' : '开始评估' }}
        </button>
      </div>
    </div>

    <div class="factor-controls">
      <div class="factor-field">
        <label for="factor-source">来源</label>
        <select id="factor-source" v-model="source" @change="onSourceChange">
          <option v-for="item in sourceChoices" :key="item.value" :value="item.value">
            {{ item.label }}
          </option>
        </select>
      </div>
      <div class="factor-field">
        <label for="factor-preset">按类型填参数并筛选</label>
        <select id="factor-preset" v-model="preset" @change="applyPreset">
          <option value="">全部类型</option>
          <option v-for="item in presetChoices" :key="item.category" :value="item.category">
            {{ item.category }} · {{ item.rebalance }}/{{ item.horizon }}
          </option>
        </select>
      </div>
      <div class="factor-field factor-auto-param">
        <label>参数模式</label>
        <label class="factor-check">
          <input v-model="autoParams" class="factor-checkbox" type="checkbox" />
          <span>每个因子用推荐参数</span>
        </label>
      </div>
      <div class="factor-field">
        <label for="factor-start">开始日期</label>
        <input id="factor-start" v-model="startDate" type="date" />
      </div>
      <div class="factor-field">
        <label for="factor-end">结束日期</label>
        <input id="factor-end" v-model="endDate" type="date" />
      </div>
      <div class="factor-field">
        <label for="factor-rebalance">截面间隔</label>
        <select id="factor-rebalance" v-model.number="rebalance" :disabled="autoParams">
          <option v-for="choice in rebalanceChoices" :key="choice" :value="choice">
            {{ choice }}日
          </option>
        </select>
      </div>
      <div class="factor-field">
        <label for="factor-horizon">前瞻期</label>
        <select id="factor-horizon" v-model.number="horizon" :disabled="autoParams">
          <option v-for="choice in horizons" :key="choice" :value="choice">
            {{ choice }}日
          </option>
        </select>
      </div>
    </div>

    <div class="factor-picker">
      <label for="factor-selected">指定因子（可选，多选）</label>
      <select
        id="factor-selected"
        v-model="selectedFactors"
        multiple
        size="6"
        @change="onFactorsChange"
      >
        <option v-for="item in availableFactors" :key="item.name" :value="item.name">
          {{ item.name }} · {{ item.label }}
          <template v-if="item.recommended">
            · {{ item.recommended.rebalance }}/{{ item.recommended.horizon }}
          </template>
        </option>
      </select>
      <div class="sub-meta" style="margin: 4px 0 0">
        不选 = 按来源/类别评估一批；选一个 = 只评估该因子并自动填推荐参数；多选 = 只评估选中的因子。
        <button
          v-if="selectedFactors.length"
          class="btn ghost"
          style="margin-left: 8px"
          @click="clearSelectedFactors"
        >
          清空选择
        </button>
      </div>
    </div>

    <div class="sub-meta" style="margin-top: 8px">
      一次评估 {{ factorTotal }} 个因子
      <span v-if="source === 'all'">（含导入因子，评估较慢）</span>
      <span v-if="meta">
        ｜单次最长 {{ meta.limits.max_years }} 年｜至少
        {{ meta.limits.min_sections }} 个有效截面
      </span>
    </div>
    <MetricHelp scope="factor" style="margin-top: 10px" />

    <div v-if="error" class="error-bar" style="margin-top: 10px">{{ error }}</div>

    <div v-if="loadingText" class="factor-progress">{{ loadingText }}</div>

    <template v-if="result">
      <div ref="resultHead" class="factor-result-head">
        <div>
          <strong>{{ result.config.start }} → {{ result.config.end }}</strong>
          <span class="badge" style="margin-left: 8px">#{{ result.id }}</span>
          <div class="sub-meta" style="margin: 4px 0 0">
            {{ result.sections }} 个截面｜{{ result.evaluated_dates }} 个有效期｜{{
              result.factors.length
            }}
            个因子
            <span v-if="elapsedText">｜耗时 {{ elapsedText }} 秒</span>
            <span v-if="result.created_at">｜{{ fmtTime(result.created_at) }}</span>
          </div>
        </div>
        <span class="sub-meta" style="margin: 0">
          {{
            result.config.auto_params
              ? '每个因子按各自推荐参数'
              : `${result.config.rebalance}日截面 · 前瞻 ${result.config.horizon}日`
          }}
        </span>
      </div>

      <div class="factor-categories">
        <button
          class="chip factor-chip"
          :class="{ active: category === '' }"
          @click="category = ''"
        >
          全部
          <span class="factor-chip-note">{{ result.factors.length }}</span>
        </button>
        <button
          v-for="item in categories"
          :key="item.name"
          class="chip factor-chip"
          :class="{ active: category === item.name }"
          @click="category = item.name"
        >
          {{ item.name }}
          <span class="factor-chip-note">{{ item.count }}</span>
        </button>
      </div>

      <div class="screen-table-wrap factor-table-wrap">
        <table class="screen-table factor-table">
          <thead>
            <tr>
              <th class="sortable" @click="toggleResultSort('rank')">#{{ resultSortMark('rank') }}</th>
              <th class="sortable" @click="toggleResultSort('name')">因子{{ resultSortMark('name') }}</th>
              <th class="sortable" @click="toggleResultSort('category')">类别{{ resultSortMark('category') }}</th>
              <th class="sortable" @click="toggleResultSort('params')">参数{{ resultSortMark('params') }}</th>
              <th class="sortable" @click="toggleResultSort('coverage')">覆盖{{ resultSortMark('coverage') }}</th>
              <th class="sortable" @click="toggleResultSort('ic_mean')">IC均值{{ resultSortMark('ic_mean') }}</th>
              <th class="sortable" @click="toggleResultSort('icir')">ICIR{{ resultSortMark('icir') }}</th>
              <th class="sortable" @click="toggleResultSort('t_stat')">t值{{ resultSortMark('t_stat') }}</th>
              <th class="sortable" @click="toggleResultSort('positive_ratio')">正IC占比{{ resultSortMark('positive_ratio') }}</th>
              <th class="sortable" @click="toggleResultSort('spread_pct')">分层价差{{ resultSortMark('spread_pct') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="row in visibleFactors"
              :key="row.name"
              class="screen-row factor-row"
              :class="{
                'factor-row-active': row.name === selectedName,
                'factor-row-dim': !row.usable,
              }"
              :title="rowTitle(row)"
              @click="selectFactor(row.name)"
            >
              <td class="mono">{{ row.rank }}</td>
              <td>
                <span class="factor-name">{{ row.label }}</span>
                <span class="factor-code mono">{{ row.name }}</span>
              </td>
              <td>{{ row.category }}</td>
              <td class="mono">{{ row.rebalance ?? '—' }}/{{ row.horizon }}</td>
              <td :title="`${row.distinct} 个不同取值`">{{ covPct(row.coverage) }}</td>
              <td :class="tone(row.ic_mean)">{{ signed(row.ic_mean, 4) }}</td>
              <td :class="tone(row.icir)">{{ signed(row.icir, 3) }}</td>
              <td>{{ signed(row.t_stat, 2) }}</td>
              <td>{{ sharePct(row.positive_ratio) }}</td>
              <td :class="tone(row.spread_pct)" title="Q5 − Q1，百分点">
                {{ num(row.spread_pct, 2) }}
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="selectedFactor" class="factor-detail">
        <div class="factor-detail-head">
          <div>
            <div class="factor-detail-title">
              <strong>{{ selectedFactor.label }}</strong>
              <span class="factor-code mono">{{ selectedFactor.name }}</span>
              <span class="factor-tag">{{ selectedFactor.category }}</span>
            </div>
            <div class="factor-tags">
              <span class="factor-tag">先验 {{ selectedFactor.expected }}</span>
              <span class="factor-tag" :class="tone(selectedFactor.ic_mean)">
                {{ observedText(selectedFactor) }}
              </span>
              <span class="factor-tag" :class="alignTone(selectedFactor)">
                {{ alignText(selectedFactor) }}
              </span>
              <span v-if="factorNote(selectedFactor.name)" class="factor-note">
                {{ factorNote(selectedFactor.name) }}
              </span>
            </div>
          </div>
          <div class="factor-detail-meta">
            <span>t值 {{ signed(selectedFactor.t_stat, 2) }}</span>
            <span>IC均值 {{ signed(selectedFactor.ic_mean, 4) }}</span>
            <span>ICIR {{ signed(selectedFactor.icir, 3) }}</span>
            <span>{{ selectedFactor.n_dates }} 个有效期</span>
            <span>覆盖 {{ covPct(selectedFactor.coverage) }}</span>
            <span>{{ selectedFactor.distinct }} 个不同取值</span>
          </div>
        </div>

        <ResearchCommentary
          :key="`${result.id}:${selectedFactor.name}`"
          label="复核当前因子"
          :request="() => api.factorCommentary(result!.id, selectedFactor!.name)"
        />
        <div class="factor-charts">
          <div class="factor-chart-block">
            <div class="factor-chart-title">IC 时序（逐截面秩相关，虚线为零轴）</div>
            <div v-if="selectedFactor.ic_series.length" ref="icEl" class="factor-chart"></div>
            <div v-else class="factor-chart-empty">该因子没有可用的 IC 序列</div>
          </div>
          <div class="factor-chart-block">
            <div class="factor-chart-title">分层收益（Q1 → Q5 平均前瞻收益）</div>
            <div v-if="selectedFactor.quantiles.length" ref="quantEl" class="factor-chart"></div>
            <div v-else class="factor-chart-empty">
              该因子取值过少，不做分组（只看秩相关）
            </div>
          </div>
        </div>

        <div class="sub-meta" style="margin: 8px 0 0">
          分层价差 Q5 − Q1：
          <span :class="tone(selectedFactor.spread_pct)">
            {{ spreadText(selectedFactor.spread_pct) }}
          </span>
          <span v-if="selectedFactor.quantiles.length">
            ｜每层每期约 {{ avgNames(selectedFactor.quantiles) }} 只
          </span>
        </div>
      </div>
    </template>

    <div v-if="!result && !loading" class="loading" style="margin-top: 12px">
      选好区间后点「开始评估」：会逐截面算秩相关，并按因子值分五层看未来收益。
    </div>

    <div v-if="runs.length" class="factor-history">
      <div class="sub-meta" style="margin: 0 0 6px">历史评估（{{ runs.length }}）——点击载入</div>
      <div class="factor-run-list">
        <div class="factor-run-row head">
          <span>#</span>
          <span>区间 / 参数</span>
          <span>截面 / 有效期</span>
          <span>最优因子</span>
          <span>ICIR</span>
        </div>
        <div
          v-for="run in runs"
          :key="run.id"
          class="factor-run-row"
          :class="{ active: result?.id === run.id }"
          @click="loadRun(run.id)"
        >
          <span class="mono">#{{ run.id }}</span>
          <span class="factor-run-title">
            <span>{{ run.spec.start ?? '—' }} → {{ run.spec.end ?? '—' }}</span>
            <span class="sub-meta" style="margin: 0">
              {{
                run.spec.auto_params
                  ? '按因子参数'
                  : `${run.spec.rebalance ?? '—'}日截面 · 前瞻 ${run.spec.horizon ?? '—'}日`
              }}
              · {{ run.spec.factors.length }} 个因子 ·
              {{ fmtTime(run.created_at) }}
            </span>
          </span>
          <span>{{ run.sections }} / {{ run.evaluated_dates }}</span>
          <span>
            {{ run.top_factor.label }}
            <span class="factor-code mono">{{ run.top_factor.name }}</span>
          </span>
          <span :class="tone(run.top_factor.icir)">{{ signed(run.top_factor.icir, 3) }}</span>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.factor-picker {
  margin-top: 10px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.factor-picker label {
  font-size: 12px;
  color: var(--muted);
}
.factor-auto-param .factor-check {
  display: flex;
  align-items: center;
  gap: 6px;
  min-height: 34px;
  padding: 0;
  color: var(--text);
  white-space: nowrap;
  font-size: 12px;
  font-weight: 500;
}
.factor-auto-param .factor-checkbox {
  width: 16px !important;
  height: 16px;
  min-width: 16px;
  padding: 0 !important;
  margin: 0;
  flex: 0 0 16px;
  border: 0 !important;
  border-radius: 0 !important;
  background: transparent !important;
  box-shadow: none !important;
  accent-color: var(--accent);
}
.factor-auto-param .factor-check span {
  line-height: 1.2;
}
.factor-picker select {
  width: 100%;
  min-height: 130px;
  background: var(--bg-soft);
  border: 1px solid var(--border);
  color: var(--text);
  padding: 5px 8px;
  border-radius: 4px;
}
.factor-table th.sortable {
  cursor: pointer;
  user-select: none;
  white-space: nowrap;
}
.factor-table th.sortable:hover {
  color: var(--text);
}
</style>
