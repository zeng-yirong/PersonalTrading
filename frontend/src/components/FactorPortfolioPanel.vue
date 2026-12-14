<script setup lang="ts">
import { chartInk, onChartThemeChange } from '../chartTheme'
import * as echarts from '../charts'
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { api } from '../api'
import type { FactorPortfolioResult, GovernanceItem } from '../types'
import MetricHelp from './MetricHelp.vue'

const props = withDefaults(defineProps<{ presetFactor?: string }>(), { presetFactor: '' })

const loading = ref(false)
const error = ref('')
const notice = ref('')
const library = ref<GovernanceItem[]>([])
const portfolio = ref<FactorPortfolioResult | null>(null)
const chartEl = ref<HTMLDivElement | null>(null)
let chart: echarts.ECharts | null = null

const form = ref({
  factors: [] as string[],
  rebalance: 20,
  top_n: 30,
  composite: false,
  cost_bps: 20,
})

function messageOf(exc: unknown) {
  return exc instanceof Error ? exc.message : String(exc)
}

function pct(value: unknown, digits = 2): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '—'
  return `${(value * 100).toFixed(digits)}%`
}

function num(value: unknown, digits = 3): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '—'
  return value.toFixed(digits)
}

function signed(value: unknown, digits = 2): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '—'
  return `${value > 0 ? '+' : ''}${(value * 100).toFixed(digits)}%`
}

async function loadLibrary() {
  try {
    const meta = await api.factorGovernance()
    library.value = meta.factors.filter(
      (item) =>
        item.governance_status === 'qualified'
        && (item.source === 'production' || item.source === 'zoo'),
    )
    if (props.presetFactor && !form.value.factors.includes(props.presetFactor)) {
      if (library.value.some((item) => item.name === props.presetFactor)) {
        form.value.factors.push(props.presetFactor)
      } else {
        error.value = `因子 ${props.presetFactor} 不是「合格」状态，不能用于组合`
      }
    }
  } catch (exc) {
    error.value = `因子库加载失败：${messageOf(exc)}`
  }
}

async function run() {
  if (loading.value) return
  if (!form.value.factors.length) {
    error.value = '至少选择一个因子'
    return
  }
  loading.value = true
  error.value = ''
  notice.value = '组合回测中（走真实回测引擎，可能较慢）…'
  try {
    const data = await api.factorPortfolio({
      factors: form.value.factors,
      rebalance: form.value.rebalance,
      top_n: form.value.top_n,
      composite: form.value.composite,
      cost_bps: form.value.cost_bps,
    })
    portfolio.value = data
    await nextTick()
    renderChart()
    notice.value = '回测完成'
  } catch (exc) {
    error.value = messageOf(exc)
  } finally {
    loading.value = false
  }
}

function renderChart() {
  const el = chartEl.value
  const data = portfolio.value
  if (!el || !data || !data.equity.length) return
  if (chart && chart.getDom() !== el) {
    chart.dispose()
    chart = null
  }
  if (!chart) chart = echarts.init(el, undefined, { renderer: 'canvas' })
  chart.setOption(
    {
      backgroundColor: 'transparent',
      animation: false,
      tooltip: { trigger: 'axis' },
      grid: { left: 52, right: 16, top: 18, bottom: 34 },
      xAxis: {
        type: 'category',
        data: data.dates,
        axisLabel: { color: chartInk('--muted', '#8fa0b5'), fontSize: 10 },
        axisLine: { lineStyle: { color: chartInk('--border', '#223041') } },
      },
      yAxis: {
        type: 'value',
        scale: true,
        axisLabel: { color: chartInk('--muted', '#8fa0b5'), fontSize: 10 },
        splitLine: { lineStyle: { color: chartInk('--border-soft', 'rgba(34,48,65,0.55)') } },
      },
      series: [
        {
          name: '净值',
          type: 'line',
          showSymbol: false,
          data: data.equity,
          lineStyle: { color: chartInk('--accent', '#ff5d5d'), width: 1.6 },
          areaStyle: { color: chartInk('--accent-soft', 'rgba(255,93,93,0.08)') },
        },
      ],
    },
    true,
  )
}

watch(
  () => props.presetFactor,
  (value) => {
    if (value && !form.value.factors.includes(value)) {
      form.value.factors.push(value)
    }
  },
)

onMounted(loadLibrary)

onBeforeUnmount(() => {
  chart?.dispose()
  chart = null
})

onChartThemeChange(() => {
  if (chart) renderChart()
})
</script>

<template>
  <section class="panel card factor-portfolio">
    <div class="research-head">
      <div>
        <h3 style="margin: 0">组合回测</h3>
        <div class="sub-meta" style="margin-top: 4px">
          月/周调仓、等权 TopN；直接调用 `backtest.engine`（T+1、涨跌停、停牌、费用、整手）
        </div>
      </div>
      <button class="btn" :disabled="loading" @click="run">
        {{ loading ? '回测中…' : '开始回测' }}
      </button>
    </div>

    <div class="lab-form" style="margin-top: 12px; align-items: flex-start">
      <label style="min-width: 280px">
        因子（可多选）
        <select v-model="form.factors" multiple size="6" style="min-height: 130px">
          <option v-for="item in library" :key="item.name" :value="item.name">
            {{ item.name }} · {{ item.label }}
          </option>
        </select>
      </label>
      <label>
        调仓
        <select v-model.number="form.rebalance" :disabled="loading">
          <option :value="5">5日</option>
          <option :value="20">20日</option>
          <option :value="60">60日</option>
        </select>
      </label>
      <label>
        Top N
        <input v-model.number="form.top_n" type="number" min="5" max="100" :disabled="loading" />
      </label>
      <label>
        成本 bps
        <input v-model.number="form.cost_bps" type="number" min="0" max="200" :disabled="loading" />
      </label>
      <label class="lab-check">
        <input v-model="form.composite" type="checkbox" :disabled="loading" />
        多因子等权 composite
      </label>
    </div>

    <div v-if="error" class="error-bar" style="margin-top: 10px">{{ error }}</div>
    <div v-if="notice" class="sub-meta" style="margin-top: 8px">{{ notice }}</div>

    <MetricHelp scope="portfolio" style="margin-top: 12px" />

    <div v-if="portfolio" class="lab-metrics">
      <div><span>总收益</span><strong>{{ pct(portfolio.metrics.total_return) }}</strong></div>
      <div><span>CAGR</span><strong>{{ pct(portfolio.metrics.cagr) }}</strong></div>
      <div><span>超额</span><strong>{{ signed(portfolio.metrics.excess_total) }}</strong></div>
      <div><span>Sharpe</span><strong>{{ num(portfolio.metrics.sharpe) }}</strong></div>
      <div><span>最大回撤</span><strong>{{ pct(portfolio.metrics.max_drawdown) }}</strong></div>
      <div><span>期数</span><strong>{{ portfolio.metrics.periods ?? '—' }}</strong></div>
      <div><span>换手</span><strong>{{ num(portfolio.metrics.avg_turnover) }}</strong></div>
    </div>
    <div v-if="portfolio" ref="chartEl" class="lab-chart"></div>
  </section>
</template>

<style scoped>
.factor-portfolio {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.lab-form {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  align-items: flex-end;
}
.lab-form label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--muted);
}
.lab-form input,
.lab-form select {
  background: var(--bg-soft);
  border: 1px solid var(--border);
  color: var(--text);
  padding: 5px 8px;
  border-radius: 4px;
}
.lab-check {
  flex-direction: row !important;
  align-items: center;
  gap: 6px !important;
  padding-bottom: 6px;
  color: var(--text);
}
.lab-check input[type='checkbox'] {
  width: 16px;
  height: 16px;
  min-width: 16px;
  padding: 0;
  flex: 0 0 16px;
  accent-color: var(--accent);
}
.lab-metrics {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(120px, 1fr));
  gap: 8px;
  margin-top: 4px;
}
.lab-metrics > div {
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 8px 10px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--muted);
}
.lab-metrics strong {
  color: var(--text);
  font-size: 16px;
}
.lab-chart {
  width: 100%;
  height: 300px;
  margin-top: 8px;
}
</style>
