<script setup lang="ts">
import * as echarts from 'echarts'
import { computed, nextTick, onActivated, onBeforeUnmount, onDeactivated, onMounted, ref } from 'vue'
import { api } from '../api'
import type {
  BacktestBudgetCompare,
  BacktestMeta,
  BacktestRequest,
  BacktestResult,
  BudgetMode,
  ScreenQueryPayload,
  StrategyRecommendation,
} from '../types'

const root = ref<HTMLElement | null>(null)
const chartEl = ref<HTMLDivElement | null>(null)
const budgetCompareEl = ref<HTMLDivElement | null>(null)
const resultHead = ref<HTMLElement | null>(null)

const meta = ref<BacktestMeta | null>(null)
const pendingQuery = ref<ScreenQueryPayload | null>(null)
const title = ref('')

const startDate = ref('')
const endDate = ref('')
const rebalance = ref(20)
const topN = ref(10)
const slippage = ref(5)
const stopLoss = ref(0)
const takeProfit = ref(0)
const trailingStop = ref(0)
const maxHold = ref(0)
const exitPreset = ref<'none' | 'short' | 'mid' | 'long' | ''>('')
const exitPresets = computed(() => meta.value?.exits_presets ?? [])
const activePreset = computed(() => exitPresets.value.find(item => item.key === exitPreset.value))
function applyExitPreset() {
  const preset = activePreset.value
  if (!preset) return
  stopLoss.value = preset.rule.stop_loss_pct
  takeProfit.value = preset.rule.take_profit_pct
  trailingStop.value = preset.rule.trailing_stop_pct
  maxHold.value = preset.rule.max_holding_days
}

/** 每次选中策略都按它的周期预填退出参数；周期缺失按长线处理。 */
function applyHorizonExit(horizon?: string | null) {
  const key = (horizon || '').trim().toLowerCase()
  const preset = exitPresets.value.find(item => item.key === key)
    ?? exitPresets.value.find(item => item.key === 'long')
  if (!preset) return false
  exitPreset.value = preset.key as typeof exitPreset.value
  applyExitPreset()
  return true
}
const initialCash = ref<number | null>(null)
const benchmark = ref('')
const budgetMode = ref<BudgetMode>()
const budgetOptions = computed(() => (meta.value?.budget_profiles ?? [])
  .filter(p => p.active || p.version === budgetMode.value))
const selectedBudget = computed(() => budgetOptions.value.find(p => p.version === budgetMode.value))
const fixedCap = ref(100)
const legacySchedule = ref(false)
const stateLabel: Record<string, string> = {fixed: '固定', open: '开放', selective: '审慎', closed: '市场关闭', unavailable: '数据不足'}

const loading = ref(false)
const loadingText = ref('')
const error = ref('')
const result = ref<BacktestResult | null>(null)
const budgetCompare = ref<BacktestBudgetCompare | null>(null)
const budgetCompareLoading = ref(false)
const budgetCompareError = ref('')
const budgetCounts = computed(() => {
  const counts: Record<string, number> = {}
  for (const p of result.value?.periods ?? []) {
    if (p.budget) counts[p.budget.state] = (counts[p.budget.state] ?? 0) + 1
  }
  return Object.entries(counts).map(([state, n]) => `${stateLabel[state]} ${n} 期`).join(' · ')
})
const selectedPeriod = ref<number | null>(null)
const showSpec = ref(false)
const exitSummary = computed(() => {
  const rule = result.value?.metrics.exit_rule
  if (!rule) return ''
  const parts: string[] = []
  if (rule.stop_loss_pct) parts.push(`止损 ${rule.stop_loss_pct}%`)
  if (rule.take_profit_pct) parts.push(`止盈 ${rule.take_profit_pct}%`)
  if (rule.trailing_stop_pct) parts.push(`移动止损 ${rule.trailing_stop_pct}%`)
  if (rule.max_holding_days) parts.push(`最长持有 ${rule.max_holding_days} 日`)
  if (!parts.length) return ''
  const counts = result.value?.metrics.exits
  const fired = counts ? counts.stop + counts.take + counts.trail + counts.time : 0
  return `${parts.join(' + ')}（触发 ${fired} 次）`
})

let chart: echarts.ECharts | null = null
let budgetChart: echarts.ECharts | null = null
let observer: ResizeObserver | null = null
let budgetObserver: ResizeObserver | null = null
let metaReady: Promise<void> | null = null

const rebalanceChoices = computed<number[]>(
  () => meta.value?.rebalance_choices ?? [5, 10, 20, 60],
)
const maxTopN = computed(() => meta.value?.limits.top_n ?? 50)
const maxRebalance = computed(() => meta.value?.limits.rebalance ?? 250)
const querySummary = computed(() => {
  const query = pendingQuery.value
  if (!query) return ''
  return `${query.title || '未命名条件'} · ${query.filters.length} 个筛选条件`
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

function pct(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return `${value > 0 ? '+' : ''}${value.toFixed(digits)}%`
}

function num(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return value.toFixed(digits)
}

function money(value: number | null | undefined, digits = 0): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return value.toLocaleString('zh-CN', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  })
}

function weightPct(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return `${(value * 100).toFixed(2)}%`
}

function clamp(value: number, low: number, high: number, fallback: number): number {
  if (!Number.isFinite(value)) return fallback
  return Math.min(high, Math.max(low, Math.round(value)))
}

function clampFloat(value: number, low: number, high: number, fallback = 0): number {
  if (!Number.isFinite(value)) return fallback
  return Math.min(high, Math.max(low, value))
}

function buildRequest(query: ScreenQueryPayload): BacktestRequest {
  const payload: BacktestRequest = {
    query,
    budget_mode: budgetMode.value,
    empty_signal_policy: legacySchedule.value && budgetMode.value === 'fixed' && fixedCap.value === 100 ? 'legacy_skip' : 'rebalance',
    ...(budgetMode.value === 'fixed' ? { fixed_cap_pct: clamp(fixedCap.value, 0, 100, 100) } : {}),
    rebalance: clamp(rebalance.value, 1, maxRebalance.value, 20),
    top_n: clamp(topN.value, 1, maxTopN.value, 10),
    slippage_bps: Number.isFinite(slippage.value)
      ? Math.min(200, Math.max(0, slippage.value))
      : 5,
    exits: {
      stop_loss_pct: clampFloat(stopLoss.value, 0, 50),
      take_profit_pct: clampFloat(takeProfit.value, 0, 200),
      trailing_stop_pct: clampFloat(trailingStop.value, 0, 50),
      max_holding_days: clamp(maxHold.value, 0, 250, 0),
    },
  }
  if (startDate.value) payload.start = startDate.value
  if (endDate.value) payload.end = endDate.value
  if (title.value) payload.title = title.value
  if (initialCash.value !== null) payload.initial_cash = initialCash.value
  if (benchmark.value) payload.benchmark = benchmark.value
  if (strategyId.value) {
    payload.strategy_id = strategyId.value
    payload.use_strategy_params = !paramsManual.value
  }
  return payload
}

function disposeChart() {
  observer?.disconnect()
  observer = null
  chart?.dispose()
  chart = null
}

function disposeBudgetChart() {
  budgetObserver?.disconnect()
  budgetObserver = null
  budgetChart?.dispose()
  budgetChart = null
}

function renderBudgetCompare() {
  const data = budgetCompare.value
  if (!budgetCompareEl.value || !data?.curves.length) return
  if (budgetChart && budgetChart.getDom() !== budgetCompareEl.value) disposeBudgetChart()
  if (!budgetChart) {
    budgetChart = echarts.init(budgetCompareEl.value, undefined, { renderer: 'canvas' })
  }
  budgetChart.setOption(
    {
      backgroundColor: 'transparent',
      animation: false,
      legend: { top: 0, textStyle: { color: '#9aa7b8', fontSize: 11 } },
      tooltip: {
        trigger: 'axis',
        valueFormatter: (value: unknown) => `${value ?? '—'}%`,
      },
      grid: { left: 48, right: 18, top: 34, bottom: 28 },
      xAxis: {
        type: 'category',
        data: data.dates,
        axisLabel: { color: '#8a97a8', fontSize: 10 },
        axisLine: { lineStyle: { color: '#334155' } },
      },
      yAxis: {
        type: 'value',
        min: 0,
        max: 100,
        interval: 25,
        axisLabel: { color: '#8a97a8', fontSize: 10, formatter: '{value}%' },
        splitLine: { lineStyle: { color: 'rgba(148, 163, 184, .18)' } },
      },
      series: data.curves.map((curve, index) => ({
        name: curve.label,
        type: 'line' as const,
        data: curve.caps.map(item => item.cap_pct),
        showSymbol: false,
        step: 'end' as const,
        lineStyle: { width: index === 2 ? 2.4 : 1.6 },
      })),
    },
    true,
  )
  if (!budgetObserver && budgetCompareEl.value) {
    budgetObserver = new ResizeObserver(() => budgetChart?.resize())
    budgetObserver.observe(budgetCompareEl.value)
  }
}

async function runBudgetCompare() {
  if (budgetCompareLoading.value) return
  budgetCompareLoading.value = true
  budgetCompareError.value = ''
  try {
    const end = meta.value?.panel.end ?? endDate.value
    const start = shiftYears(end, 2)
    budgetCompare.value = await api.backtestBudgetCompare(start, end)
    await nextTick()
    renderBudgetCompare()
  } catch (exc) {
    budgetCompareError.value = messageOf(exc)
  } finally {
    budgetCompareLoading.value = false
  }
}

function toggleBudgetCompare() {
  if (budgetCompareLoading.value) return
  if (budgetCompare.value) {
    budgetCompare.value = null
    budgetCompareError.value = ''
    disposeBudgetChart()
    return
  }
  void runBudgetCompare()
}

function clearResult() {
  result.value = null
  selectedPeriod.value = null
  disposeChart()
}

function renderChart() {
  const points = result.value?.nav ?? []
  if (!chartEl.value || points.length < 2) return
  // A cleared result removes the container: never draw into a detached node.
  if (chart && chart.getDom() !== chartEl.value) disposeChart()
  if (!chart) chart = echarts.init(chartEl.value, undefined, { renderer: 'canvas' })
  const hasBenchmark = points.some((item) => item.benchmark !== null)
  const comparisons = result.value?.comparisons ?? []
  chart.setOption(
    {
      backgroundColor: 'transparent',
      animation: false,
      legend: {
        data: ['策略净值', ...(hasBenchmark ? ['基准净值'] : []), ...comparisons.map(c => c.label)],
        top: 4,
        right: 12,
        textStyle: { color: '#8fa0b5', fontSize: 11 },
        itemWidth: 14,
        itemHeight: 8,
      },
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'cross', lineStyle: { color: '#3a4b5f' } },
        backgroundColor: 'rgba(15,21,29,0.96)',
        borderColor: '#223041',
        textStyle: { color: '#e8eef6', fontSize: 12 },
        valueFormatter: (value: unknown) =>
          typeof value === 'number' ? value.toFixed(4) : '—',
      },
      grid: { left: 52, right: 18, top: 36, bottom: 38 },
      xAxis: {
        type: 'category',
        data: points.map((item) => item.trade_date),
        boundaryGap: false,
        axisLine: { lineStyle: { color: '#223041' } },
        axisLabel: { color: '#8fa0b5', fontSize: 11 },
        splitLine: { show: false },
      },
      yAxis: {
        type: 'value',
        scale: true,
        position: 'right',
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { color: '#8fa0b5', fontSize: 11 },
        splitLine: { lineStyle: { color: 'rgba(34,48,65,0.55)' } },
      },
      dataZoom: [
        { type: 'inside', start: 0, end: 100 },
        {
          type: 'slider',
          bottom: 2,
          height: 16,
          borderColor: '#223041',
          fillerColor: 'rgba(77,163,255,0.12)',
          textStyle: { color: '#8fa0b5', fontSize: 10 },
        },
      ],
      series: [
        ...comparisons.map(c => ({ name: c.label, type: 'line' as const, data: c.nav, showSymbol: false })),
        {
          name: '策略净值',
          type: 'line' as const,
          data: points.map((item) => item.nav),
          smooth: true,
          showSymbol: false,
          lineStyle: { color: '#4da3ff', width: 2 },
          itemStyle: { color: '#4da3ff' },
        },
        ...(hasBenchmark
          ? [
              {
                name: '基准净值',
                type: 'line' as const,
                data: points.map((item) => item.benchmark),
                smooth: true,
                showSymbol: false,
                lineStyle: { color: '#8fa0b5', width: 1.5, type: 'dashed' as const },
                itemStyle: { color: '#8fa0b5' },
              },
            ]
          : []),
      ],
    },
    true,
  )
  if (!observer && chartEl.value) {
    observer = new ResizeObserver(() => chart?.resize())
    observer.observe(chartEl.value)
  }
}

async function applyResult(data: BacktestResult) {
  result.value = data
  selectedPeriod.value = null
  await nextTick()
  renderChart()
}

async function loadMeta() {
  try {
    const data = await api.backtestMeta()
    meta.value = data
    if (result.value) return
    budgetMode.value ??= data.defaults.budget_mode
    rebalance.value = data.defaults.rebalance
    topN.value = data.defaults.top_n
    slippage.value = data.defaults.slippage_bps
    const exits = data.defaults.exits
    if (exits) {
      stopLoss.value = exits.stop_loss_pct ?? 0
      takeProfit.value = exits.take_profit_pct ?? 0
      trailingStop.value = exits.trailing_stop_pct ?? 0
      maxHold.value = exits.max_holding_days ?? 0
    }
    initialCash.value = data.defaults.initial_cash
    benchmark.value = data.defaults.benchmark
    if (data.panel.end) {
      endDate.value = data.panel.end
      startDate.value = shiftYears(data.panel.end, data.defaults.lookback_years || 1)
    }
  } catch (exc) {
    error.value = `回测配置加载失败：${messageOf(exc)}`
  }
}

async function run() {
  const query = pendingQuery.value
  if (!query) {
    error.value = '还没有可回测的筛选条件：请先在「选股器」里筛一次'
    return
  }
  if (loading.value) return
  loading.value = true
  loadingText.value = '回测运行中：读取历史面板，逐日模拟成交、费用与涨跌停约束…'
  error.value = ''
  clearResult()
  try {
    const data = await api.backtestRun(buildRequest(query))
    await applyResult(data)
  } catch (exc) {
    error.value = messageOf(exc)
  } finally {
    loading.value = false
    loadingText.value = ''
  }
}

async function runWith(query: ScreenQueryPayload, runTitle?: string) {
  legacySchedule.value = false
  strategyId.value = ''
  recommendation.value = null
  paramsManual.value = false
  scanNote.value = ''
  pendingQuery.value = query
  title.value = runTitle || query.title || ''
  error.value = ''
  root.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  if (metaReady) await metaReady
  await run()
}

// ---------------------------------------------------------------- 策略与推荐参数
const strategies = ref<Array<{ id: string; name: string; status: string; horizon: string }>>([])
const strategyId = ref('')
const recommendation = ref<StrategyRecommendation | null>(null)
const paramsManual = ref(false)
const scanBusy = ref(false)
const scanNote = ref('')

const SOURCE_TEXT: Record<string, string> = {
  strategy: '策略参数',
  scan: '扫描稳健区间',
  horizon: '周期默认',
}

/** 推荐值可能是 2/3 日，而内置选项只有 5/10/20/60——把缺的补进去。 */
const rebalanceOptions = computed(() => {
  const options = [...rebalanceChoices.value]
  for (const value of [rebalance.value, recommendation.value?.rebalance]) {
    if (value && !options.includes(value)) options.push(value)
  }
  return options.sort((a, b) => a - b)
})

async function loadStrategies() {
  try {
    const data = await api.strategies()
    strategies.value = data.strategies.map((item) => ({
      id: item.id,
      name: item.name,
      status: item.status,
      horizon: item.horizon || 'long',
    }))
  } catch {
    /* 策略库不可用时仍可手动回测 */
  }
}

function applyRecommendation(rec: StrategyRecommendation) {
  recommendation.value = rec
  rebalance.value = rec.rebalance
  topN.value = rec.top_n
  paramsManual.value = false
}

async function selectStrategy(id: string) {
  strategyId.value = id
  scanNote.value = ''
  if (!id) {
    recommendation.value = null
    paramsManual.value = false
    return
  }
  if (metaReady) await metaReady
  try {
    const detail = await api.strategyDetail(id)
    applyRecommendation(detail.recommended)
    applyHorizonExit(detail.horizon)
    pendingQuery.value = detail.query
    title.value = detail.name
  } catch (exc) {
    error.value = `读取策略失败：${messageOf(exc)}`
  }
}

function onParamChange() {
  if (recommendation.value) paramsManual.value = true
}

function resetParams() {
  const rec = recommendation.value
  if (!rec) return
  rebalance.value = rec.rebalance
  topN.value = rec.top_n
  paramsManual.value = false
}

async function scanParams() {
  if (!strategyId.value || scanBusy.value) return
  scanBusy.value = true
  scanNote.value = '扫描中：15 个网格点（3 档持仓 × 5 档调仓），约 3–5 分钟…'
  try {
    const result = await api.strategyScan(strategyId.value)
    if (result.steady && result.rebalance && result.top_n) {
      rebalance.value = result.rebalance
      topN.value = result.top_n
      paramsManual.value = false
      scanNote.value = `推荐 ${result.rebalance} 日 / ${result.top_n} 只：${result.reason}`
    } else {
      scanNote.value = `没有稳健区间：${result.reason}`
    }
    const detail = await api.strategyDetail(strategyId.value)
    recommendation.value = detail.recommended
  } catch (exc) {
    scanNote.value = `扫描失败：${messageOf(exc)}`
  } finally {
    scanBusy.value = false
  }
}

/** 从策略库点「用它回测」：带入条件 + 推荐参数并直接开跑。 */
async function playStrategy(row: {
  id: string
  name: string
  query: ScreenQueryPayload
}) {
  legacySchedule.value = false
  strategyId.value = row.id
  title.value = row.name
  pendingQuery.value = row.query
  error.value = ''
  scanNote.value = ''
  root.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  if (metaReady) await metaReady
  await selectStrategy(row.id)
  await run()
}

function togglePeriod(index: number) {
  selectedPeriod.value = selectedPeriod.value === index ? null : index
}

onMounted(() => {
  metaReady = loadMeta()
  void loadStrategies()
})

onBeforeUnmount(() => {
  disposeChart()
  disposeBudgetChart()
})

defineExpose({ runWith, playStrategy })
onDeactivated(() => {
  disposeChart()
  disposeBudgetChart()
})
onActivated(() => {
  void nextTick(() => {
    renderChart()
    renderBudgetCompare()
  })
})
</script>

<template>
  <section ref="root" class="panel card">
    <div class="research-head">
      <div>
        <h3 style="margin: 0">回测</h3>
      </div>
      <div style="display: flex; align-items: center; gap: 8px">
        <button class="btn" :disabled="loading || !pendingQuery" @click="run">
          {{ loading ? '回测中…' : '开始回测' }}
        </button>
      </div>
    </div>

    <div class="backtest-controls" :class="{ 'with-fixed-cap': budgetMode === 'fixed' }">
      <div class="backtest-strategy">
        <div class="backtest-field">
          <label for="backtest-strategy">策略</label>
          <select
            id="backtest-strategy"
            :value="strategyId"
            @change="selectStrategy(($event.target as HTMLSelectElement).value)"
          >
            <option value="">（不用策略，手动参数）</option>
            <option v-for="item in strategies" :key="item.id" :value="item.id">
              {{ item.name }}（{{ item.status }}·{{ item.horizon }}）
            </option>
          </select>
        </div>
        <div v-if="recommendation" class="backtest-reco">
          <span class="reco-badge">推荐 {{ recommendation.rebalance }} 日 / {{ recommendation.top_n }} 只</span>
          <span class="sub-meta">来源：{{ SOURCE_TEXT[recommendation.source] }}（{{ recommendation.reason }}）</span>
          <span v-if="paramsManual" class="reco-manual">已改：按手动参数跑</span>
          <span v-if="recommendation.stale" class="reco-stale" :title="recommendation.stale_note">
            ⚠ 数据已变，建议重扫
          </span>
          <button type="button" class="btn ghost" @click="resetParams">恢复推荐</button>
          <button type="button" class="btn ghost" :disabled="scanBusy" @click="scanParams">
            {{ scanBusy ? '扫描中…' : '扫描参数' }}
          </button>
          <span v-if="scanNote" class="sub-meta">{{ scanNote }}</span>
        </div>
      </div>
      <div class="backtest-field">
        <label for="budget-mode">市场仓位策略</label>
        <select id="budget-mode" v-model="budgetMode">
          <option value="fixed">固定上限</option>
          <option v-for="p in budgetOptions" :key="p.version" :value="p.version">
            {{ p.active ? '' : '历史复现 · ' }}{{ p.label }}{{ p.version === meta?.defaults.budget_mode ? '（默认）' : '' }}
          </option>
        </select>
        <small v-if="selectedBudget" class="sub-meta">
          趋势/宽度/流动性/情绪/风险：
          {{ [selectedBudget.weights.trend, selectedBudget.weights.breadth, selectedBudget.weights.liquidity, selectedBudget.weights.sentiment, selectedBudget.weights.risk].map(x => Math.round(x * 100)).join('/') }}%
          <template v-if="selectedBudget.raise_confirmation_days === 2"> · 取当日与上一交易日的较低预算</template>
        </small>
      </div>
      <div v-if="budgetMode === 'fixed'" class="backtest-field">
        <label for="fixed-cap">固定仓位上限（%）</label>
        <input id="fixed-cap" v-model.number="fixedCap" type="number" min="0" max="100" step="1" />
        <label v-if="fixedCap === 100" class="sub-meta legacy-schedule">
        <input type="checkbox" v-model="legacySchedule" /> 复现旧版（跳过空名单调仓日）
        </label>
      </div>
      <div class="backtest-field">
        <label for="backtest-start">开始日期</label>
        <input id="backtest-start" v-model="startDate" type="date" />
      </div>
      <div class="backtest-field">
        <label for="backtest-end">结束日期</label>
        <input id="backtest-end" v-model="endDate" type="date" />
      </div>
      <div class="backtest-field">
        <label for="backtest-rebalance">调仓周期</label>
        <select id="backtest-rebalance" v-model.number="rebalance" @change="onParamChange">
          <option v-for="choice in rebalanceOptions" :key="choice" :value="choice">
            {{ choice }}日
          </option>
        </select>
      </div>
      <div class="backtest-field">
        <label for="backtest-topn">持仓数量</label>
        <input
          id="backtest-topn"
          v-model.number="topN"
          type="number"
          @change="onParamChange"
          min="1"
          :max="maxTopN"
          step="1"
        />
      </div>
      <div class="backtest-field">
        <label for="backtest-slippage">滑点（bp）</label>
        <input
          id="backtest-slippage"
          v-model.number="slippage"
          type="number"
          min="0"
          max="200"
          step="1"
        />
      </div>
      <div class="backtest-field">
        <label for="backtest-stop">止损（%）</label>
        <input id="backtest-stop" v-model.number="stopLoss" type="number" min="0" max="50" step="0.5" @input="exitPreset = ''" />
      </div>
      <div class="backtest-field">
        <label for="backtest-take">止盈（%）</label>
        <input id="backtest-take" v-model.number="takeProfit" type="number" min="0" max="200" step="0.5" @input="exitPreset = ''" />
      </div>
      <div class="backtest-field">
        <label for="backtest-trail">移动止损（%）</label>
        <input id="backtest-trail" v-model.number="trailingStop" type="number" min="0" max="50" step="0.5" @input="exitPreset = ''" />
      </div>
      <div class="backtest-field">
        <label for="backtest-hold">最长持有（日）</label>
        <input id="backtest-hold" v-model.number="maxHold" type="number" min="0" max="250" step="1" @input="exitPreset = ''" />
      </div>
      <div v-if="exitPresets.length" class="backtest-field">
        <label for="backtest-exit-preset">按周期预设</label>
        <select id="backtest-exit-preset" v-model="exitPreset" @change="applyExitPreset()">
          <option value="">手动</option>
          <option v-for="preset in exitPresets" :key="preset.key" :value="preset.key">
            {{ preset.label }}
          </option>
        </select>
      </div>
    </div>

    <div v-if="activePreset" class="sub-meta" style="margin-top: 6px">
      {{ activePreset.label }}：{{ activePreset.evidence }}
    </div>
    <div class="sub-meta" style="margin-top: 6px">
      退出规则：0 = 关闭。收盘判定、次日按成交模式卖出（T+1；不使用盘中最低价，跳空按实际成交价）。
    </div>

    <div v-if="pendingQuery" class="sub-meta" style="margin-top: 8px">
      当前条件：{{ querySummary }}｜初始资金 {{ money(initialCash, 0) }} 元｜基准
      {{ benchmark || '000300.SH' }}
    </div>

    <div v-if="error" class="error-bar" style="margin-top: 10px">{{ error }}</div>

    <div v-if="loadingText" class="loading" style="margin-top: 10px">{{ loadingText }}</div>

    <template v-if="result">
      <div ref="resultHead" class="backtest-result-head">
        <div>
          <strong>{{ result.title }}</strong>
          <span v-if="result.id" class="badge" style="margin-left: 8px">#{{ result.id }}</span>
          <div class="sub-meta" style="margin: 4px 0 0">
            {{ result.metrics.start }} → {{ result.metrics.end }}｜{{
              result.metrics.trading_days
            }}
            个交易日｜{{ result.metrics.periods }} 期（空仓 {{ result.metrics.empty_periods }} 期）
            <span v-if="result.coverage">
              ｜覆盖 {{ result.coverage.dates }} 个截面 / {{ result.coverage.rows }} 行
            </span>
          </div>
        </div>
        <span class="sub-meta" style="margin: 0">
          {{ result.spec.rebalance }}日调仓 · {{ result.spec.top_n }}只 · 滑点
          {{ result.spec.slippage_bps }}bp
          <template v-if="exitSummary"> · {{ exitSummary }}</template>
        </span>
      </div>

      <div class="backtest-metrics">
        <div class="backtest-stat">
          <span class="backtest-stat-label">策略收益</span>
          <strong :class="tone(result.metrics.total_return_pct)">
            {{ pct(result.metrics.total_return_pct) }}
          </strong>
          <span class="backtest-stat-note">年化 {{ pct(result.metrics.cagr_pct) }}</span>
        </div>
        <div class="backtest-stat">
          <span class="backtest-stat-label">基准收益</span>
          <strong :class="tone(result.metrics.benchmark_return_pct)">
            {{ pct(result.metrics.benchmark_return_pct) }}
          </strong>
          <span class="backtest-stat-note">年化 {{ pct(result.metrics.benchmark_cagr_pct) }}</span>
        </div>
        <div class="backtest-stat">
          <span class="backtest-stat-label">超额年化</span>
          <strong :class="tone(result.metrics.excess_cagr_pct)">
            {{ pct(result.metrics.excess_cagr_pct) }}
          </strong>
          <span class="backtest-stat-note">平均每期超额 {{ pct(result.metrics.avg_excess_pct) }}</span>
        </div>
        <div class="backtest-stat">
          <span class="backtest-stat-label">最大回撤</span>
          <strong :class="tone(result.metrics.max_drawdown_pct)">
            {{ pct(result.metrics.max_drawdown_pct) }}
          </strong>
          <span class="backtest-stat-note">年化波动 {{ pct(result.metrics.volatility_pct) }}</span>
        </div>
        <div class="backtest-stat">
          <span class="backtest-stat-label">夏普比率</span>
          <strong>{{ num(result.metrics.sharpe) }}</strong>
          <span class="backtest-stat-note">平均每期 {{ pct(result.metrics.avg_period_pct) }}</span>
        </div>
        <div class="backtest-stat">
          <span class="backtest-stat-label">胜率</span>
          <strong>{{ pct(result.metrics.hit_rate_pct, 1).replace('+', '') }}</strong>
          <span class="backtest-stat-note">{{ result.metrics.periods }} 期中跑赢基准</span>
        </div>
        <div class="backtest-stat">
          <span class="backtest-stat-label">仓位</span>
          <strong>{{ pct(result.metrics.exposure_pct, 1).replace('+', '') }}</strong>
          <span class="backtest-stat-note">平均持仓 {{ num(result.metrics.avg_positions) }} 只</span>
        </div>
        <div class="backtest-stat">
          <span class="backtest-stat-label">成交</span>
          <strong>{{ result.metrics.trades }} 笔</strong>
          <span class="backtest-stat-note">费用 {{ money(result.metrics.fees, 2) }} 元</span>
        </div>
      </div>

      <div v-if="result.warnings.length" class="warning-bar" style="margin-top: 10px">
        <ul>
          <li v-for="(warning, index) in result.warnings" :key="index">{{ warning }}</li>
        </ul>
      </div>

      <div v-if="result.comparisons?.length" class="screen-table-wrap">
        <p class="sub-meta">市场预算分布：{{ budgetCounts }}</p>
        <p class="sub-meta">同一份候选，仅在调仓日调整预算。事后参照用固定上限匹配平均实际仓位；受整手等限制不一定完全相等，并非可交易信号。</p>
        <table class="screen-table">
          <thead><tr><th>仓位策略</th><th>总收益</th><th>最大回撤</th><th>平均仓位</th><th>年化换手</th><th>费用（元）</th></tr></thead>
          <tbody><tr v-for="c in [{label: meta?.budget_profiles?.find(p => p.version === result?.spec.budget_mode)?.label ?? result.spec.budget_mode ?? '市场动态', metrics: result.metrics}, ...result.comparisons]" :key="c.label">
            <td>{{ c.label }}</td><td>{{ pct(c.metrics.total_return_pct) }}</td><td>{{ pct(c.metrics.max_drawdown_pct) }}</td>
            <td>{{ num(c.metrics.exposure_pct) }}%</td><td>{{ num(c.metrics.turnover_pct) }}%</td><td>{{ money(c.metrics.fees, 2) }}</td>
          </tr></tbody>
        </table>
      </div>
      <div v-if="result.nav.length > 1" ref="chartEl" class="backtest-nav"></div>
      <div v-else class="loading" style="margin-top: 12px">净值数据不足，无法绘制曲线。</div>

      <div class="backtest-periods">
        <div class="sub-meta" style="margin: 0 0 8px">
          分期表现（点击任意一行展开当期持仓）
          <span v-if="result.metrics.best_period">
            ｜最佳第 {{ result.metrics.best_period.index }} 期
            {{ pct(result.metrics.best_period.return_pct) }}
          </span>
          <span v-if="result.metrics.worst_period">
            ｜最差第 {{ result.metrics.worst_period.index }} 期
            {{ pct(result.metrics.worst_period.return_pct) }}
          </span>
        </div>
        <div class="screen-table-wrap">
          <table class="screen-table">
            <thead>
              <tr>
                <th>#</th>
                <th>调仓日</th>
                <th>建仓日</th>
                <th>平仓日</th>
                <th>持仓</th>
                <th>预算 / 建仓后仓位</th>
                <th>本期</th>
                <th>基准</th>
                <th>超额</th>
                <th>备注</th>
              </tr>
            </thead>
            <tbody>
              <template v-for="period in result.periods" :key="period.index">
                <tr
                  class="screen-row"
                  :class="{ 'backtest-row-active': selectedPeriod === period.index }"
                  @click="togglePeriod(period.index)"
                >
                  <td class="mono">{{ period.index }}</td>
                  <td>{{ period.signal_date }}</td>
                  <td>{{ period.entry_date }}</td>
                  <td>{{ period.exit_date }}</td>
                  <td :title="`候选 ${period.picks} 只`">{{ period.positions }}</td>
                  <td>{{ period.budget ? `${period.budget.cap_pct}% / ${num(period.entry_exposure_pct, 1)}%` : '未记录' }}</td>
                  <td :class="tone(period.return_pct)">{{ pct(period.return_pct) }}</td>
                  <td :class="tone(period.benchmark_pct)">{{ pct(period.benchmark_pct) }}</td>
                  <td :class="tone(period.excess_pct)">{{ pct(period.excess_pct) }}</td>
                  <td class="backtest-note">{{ period.note || '—' }}</td>
                </tr>
                <tr v-if="selectedPeriod === period.index" class="backtest-holdings">
                  <td colspan="11">
                    <div v-if="period.budget" class="sub-meta">
                      {{ stateLabel[period.budget.state] }}（{{ period.budget.version }}<template v-if="period.budget.score != null">，综合 {{ period.budget.score }} 分</template>）：{{ period.budget.reasons.join('；') }}<br />
                      原始候选：{{ period.candidates?.map(p => `${p.name} ${p.symbol}${period.unfilled?.[p.symbol] ? '（' + period.unfilled[p.symbol] + '）' : ''}`).join('、') || '无' }}
                    </div>
                    <div class="sub-meta" style="margin: 0 0 6px">
                      第 {{ period.index }} 期持仓 {{ period.positions }} 只（候选
                      {{ period.picks }} 只）｜{{ period.entry_exposure_pct == null ? '历史现金权重 ' + weightPct(period.cash_weight) : '建仓后现金 ' + num(100 - period.entry_exposure_pct, 1) + '%' }}｜费用
                      {{ money(period.fees, 2) }} 元
                    </div>
                    <table v-if="period.holdings.length" class="screen-table">
                      <thead>
                        <tr>
                          <th>代码</th>
                          <th>名称</th>
                          <th>权重</th>
                          <th>买入价</th>
                          <th>卖出价</th>
                          <th>个股收益</th>
                          <th>平仓日</th>
                          <th>出场</th>
                        </tr>
                      </thead>
                      <tbody>
                        <tr v-for="holding in period.holdings" :key="holding.symbol">
                          <td class="mono">{{ holding.symbol }}</td>
                          <td>{{ holding.name }}</td>
                          <td>{{ weightPct(holding.weight) }}</td>
                          <td>{{ num(holding.entry_price, 3) }}</td>
                          <td>{{ num(holding.exit_price, 3) }}</td>
                          <td :class="tone(holding.return_pct)">{{ pct(holding.return_pct) }}</td>
                          <td>{{ holding.exit_date }}</td>
                          <td :title="`最大浮亏 ${num(holding.mae_pct, 1)}% / 最大浮盈 ${num(holding.mfe_pct, 1)}%`">
                            {{ holding.exit_reason ?? '—' }}
                          </td>
                        </tr>
                      </tbody>
                    </table>
                    <div v-else class="loading">本期没有可成交的持仓。</div>
                  </td>
                </tr>
              </template>
            </tbody>
          </table>
        </div>
      </div>

      <details class="screen-query" :open="showSpec" @toggle="showSpec = !showSpec">
        <summary>查看回测参数</summary>
        <pre>{{ JSON.stringify(result.spec, null, 2) }}</pre>
      </details>
    </template>

    <section class="backtest-budget-compare">
      <div class="backtest-budget-head">
        <div>
          <h3>仓位策略对比</h3>
          <p class="sub-meta">
            不跑股票策略，只看市场层每日仓位上限变化；对比 v4、v5、v5 升仓两日确认，近 2 年。
          </p>
          <p v-if="budgetCompareLoading" class="sub-meta">
            首次计算需要读取约 500 个交易日的市场数据，约 1–2 分钟；结果缓存 1 小时。
          </p>
        </div>
        <button class="btn" :disabled="budgetCompareLoading" @click="toggleBudgetCompare">
          {{ budgetCompareLoading ? '计算中…' : budgetCompare ? '收起' : '查看近 2 年仓位变化' }}
        </button>
      </div>
      <div v-if="budgetCompareError" class="error-bar">{{ budgetCompareError }}</div>
      <template v-if="budgetCompare">
        <div class="sub-meta" style="margin: 6px 0 0">
          {{ budgetCompare.start }} → {{ budgetCompare.end }} ·
          {{ budgetCompare.curves.length }} 条仓位曲线 · 0% / 50% / 100% 三档
        </div>
        <div ref="budgetCompareEl" class="backtest-budget-chart"></div>
      </template>
    </section>
  </section>
</template>

<style scoped>
.backtest-budget-compare {
  margin-top: 1rem;
  padding: 1rem;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--panel);
}
.backtest-budget-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 1rem;
  flex-wrap: wrap;
}
.backtest-budget-head h3 { margin: 0 0 .3rem; }
.backtest-budget-head p { margin: 0; max-width: 720px; }
.backtest-budget-chart { height: 320px; margin-top: .6rem; }
</style>
