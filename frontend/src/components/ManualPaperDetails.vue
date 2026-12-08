<script setup lang="ts">
import { chartInk, onChartThemeChange } from '../chartTheme'
import * as echarts from '../charts'
import { nextTick, onActivated, onBeforeUnmount, onDeactivated, onMounted, ref } from 'vue'
import { api } from '../api'
import {
  manualAdviceApi,
  type AdviceRecord,
  type AdviceStats,
  type ManualProfile,
  type RiskLevel,
} from '../manualAdvice'
import type { StockContextPayload } from '../types'

interface Position {
  id: number
  symbol: string
  name: string | null
  shares: number
  avg_cost: number
  price: number | null
  market_value: number | null
  pnl: number | null
  pnl_pct: number | null
  opened_at: string
  run_id: number | null
  note: string | null
}

interface NavPoint {
  trade_date: string
  nav: number
  benchmark: number | null
  total: number
}

const emit = defineEmits<{
  (e: 'select', symbol: string): void
  (e: 'context', payload: StockContextPayload): void
}>()

const summary = ref<any>(null)
const positions = ref<Position[]>([])
const nav = ref<NavPoint[]>([])
const error = ref('')
const profile = ref<ManualProfile | null>(null)
const advice = ref<AdviceRecord | null>(null)
const adviceStats = ref<AdviceStats | null>(null)
const adviceBusy = ref(false)
const adviceError = ref('')
const levels: { key: RiskLevel; label: string }[] = [
  { key: 'conservative', label: '保守' },
  { key: 'balanced', label: '均衡' },
  { key: 'aggressive', label: '积极' },
]

const container = ref<HTMLDivElement | null>(null)
let chart: echarts.ECharts | null = null

function renderNav() {
  if (!container.value || nav.value.length < 2) return
  if (!chart) chart = echarts.init(container.value)
  chart.setOption({
    backgroundColor: 'transparent',
    grid: { left: 48, right: 20, top: 24, bottom: 28 },
    tooltip: { trigger: 'axis' },
    legend: { data: ['策略净值', '沪深300'], right: 10, top: 0, textStyle: { color: chartInk('--muted', '#8fa0b5') } },
    xAxis: {
      type: 'category',
      data: nav.value.map((item) => item.trade_date),
      axisLine: { lineStyle: { color: chartInk('--border', '#223041') } },
      axisLabel: { color: chartInk('--muted', '#8fa0b5') },
    },
    yAxis: {
      type: 'value',
      scale: true,
      axisLabel: { color: chartInk('--muted', '#8fa0b5') },
      splitLine: { lineStyle: { color: chartInk('--border-soft', 'rgba(127,127,127,0.15)') } },
    },
    series: [
      {
        name: '策略净值',
        type: 'line',
        smooth: true,
        showSymbol: false,
        data: nav.value.map((item) => item.nav),
        lineStyle: { color: chartInk('--accent', '#4da3ff'), width: 2 },
        itemStyle: { color: chartInk('--accent', '#4da3ff') },
      },
      {
        name: '沪深300',
        type: 'line',
        smooth: true,
        showSymbol: false,
        data: nav.value.map((item) => item.benchmark),
        lineStyle: { color: chartInk('--muted', '#8fa0b5'), width: 1.5, type: 'dashed' },
        itemStyle: { color: chartInk('--muted', '#8fa0b5') },
      },
    ],
  })
}

async function load() {
  error.value = ''
  try {
    const [s, p, n] = await Promise.all([
      api.paperSummary(),
      api.paperPositions(),
      api.paperNav(),
    ])
    summary.value = s
    positions.value = p.positions
    nav.value = n.series
    await nextTick()
    renderNav()
    await loadAdvisor()
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : String(exc)
  }
}

async function loadAdvisor() {
  adviceError.value = ''
  try {
    const [p, last, stats] = await Promise.all([
      manualAdviceApi.profile(),
      manualAdviceApi.latest(),
      manualAdviceApi.stats(),
    ])
    profile.value = p
    advice.value = last
    adviceStats.value = stats
  } catch (exc) {
    adviceError.value = exc instanceof Error ? exc.message : String(exc)
  }
}

async function changeProfile(level: RiskLevel) {
  adviceError.value = ''
  try {
    profile.value = await manualAdviceApi.setProfile(level)
    advice.value = null
  } catch (exc) {
    adviceError.value = exc instanceof Error ? exc.message : String(exc)
  }
}

function onProfileChange(event: Event) {
  const value = (event.target as HTMLSelectElement).value as RiskLevel
  void changeProfile(value)
}

async function generateAdvice(force = false) {
  if (adviceBusy.value) return
  adviceBusy.value = true
  adviceError.value = ''
  try {
    advice.value = await manualAdviceApi.generate(force)
    adviceStats.value = await manualAdviceApi.stats()
  } catch (exc) {
    adviceError.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    adviceBusy.value = false
  }
}

async function refreshScores() {
  if (adviceBusy.value) return
  adviceBusy.value = true
  adviceError.value = ''
  try {
    await manualAdviceApi.refresh()
    advice.value = await manualAdviceApi.latest()
    adviceStats.value = await manualAdviceApi.stats()
  } catch (exc) {
    adviceError.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    adviceBusy.value = false
  }
}

function actionClass(action: string): string {
  if (action === '清仓' || action === '减仓') return 'down'
  if (action === '加仓') return 'up'
  return ''
}

function fmt(value: number | null, digits = 2): string {
  if (value === null || value === undefined) return '—'
  return value.toLocaleString('zh-CN', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  })
}

function pct(value: number | null): string {
  if (value === null || value === undefined) return '—'
  return `${value >= 0 ? '+' : ''}${value.toFixed(2)}%`
}

function openContext(item: Position, event: MouseEvent) {
  emit('context', {
    symbol: item.symbol,
    name: item.name || '',
    x: event.clientX,
    y: event.clientY,
  })
}

function onResize() {
  chart?.resize()
}

onMounted(() => {
  void load()
  window.addEventListener('resize', onResize)
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', onResize)
  chart?.dispose()
  chart = null
})
onDeactivated(() => {
  chart?.dispose()
  chart = null
})
onActivated(() => {
  void nextTick(renderNav)
})
defineExpose({load})

onChartThemeChange(() => {
  if (chart) renderNav()
})
</script>

<template>
  <section class="panel card">
    <div class="research-head">
      <div>
        <h3 style="margin: 0">手动账户明细</h3>
        <div class="sub-meta" style="margin-top: 4px">
          按面板收盘价成交，含佣金/印花税/过户费；净值与沪深300 对比
        </div>
      </div>
    </div>

    <div v-if="error" class="error-bar" style="margin-top: 10px">{{ error }}</div>

    <div v-if="summary" class="paper-summary">
      <div class="paper-stat">
        <span class="paper-stat-label">总资产</span>
        <strong>{{ fmt(summary.total, 0) }}</strong>
      </div>
      <div class="paper-stat">
        <span class="paper-stat-label">现金</span>
        <strong>{{ fmt(summary.cash, 0) }}</strong>
      </div>
      <div class="paper-stat">
        <span class="paper-stat-label">持仓市值</span>
        <strong>{{ fmt(summary.market_value, 0) }}</strong>
      </div>
      <div class="paper-stat">
        <span class="paper-stat-label">累计盈亏</span>
        <strong :class="summary.pnl >= 0 ? 'up' : 'down'">
          {{ fmt(summary.pnl, 0) }}（{{ pct(summary.pnl_pct) }}）
        </strong>
      </div>
    </div>

    <section class="advisor">
      <header class="advisor-head">
        <div>
          <h4>Agent 持仓助手 <small>只读建议 · 不自动下单</small></h4>
          <div class="sub-meta">
            {{ advice?.advice.market.label || '—' }} · {{ advice?.as_of || '—' }}
          </div>
        </div>
        <div class="advisor-actions">
          <select :value="profile?.level" aria-label="风险档位" @change="onProfileChange">
            <option v-for="level in levels" :key="level.key" :value="level.key">
              {{ level.label }}
            </option>
          </select>
          <button class="btn" :disabled="adviceBusy" @click="generateAdvice(false)">
            {{ adviceBusy ? '生成中…' : '生成建议' }}
          </button>
          <button
            v-if="advice"
            class="btn ghost"
            :disabled="adviceBusy"
            @click="generateAdvice(true)"
          >
            强制刷新
          </button>
        </div>
      </header>
      <p v-if="adviceError" class="error-bar">{{ adviceError }}</p>
      <p v-else-if="advice?.degraded" class="sub-meta">
        规则输出（模型不可用：{{ advice.advice.degraded_reason || '未配置模型' }}）
      </p>
      <template v-if="advice">
        <p class="advisor-summary">
          <b>{{ advice.advice.portfolio.summary }}</b>
          <small>{{ advice.advice.cash_plan }}</small>
        </p>
        <div v-if="adviceStats" class="advisor-stats">
          <span>
            已判定 {{ adviceStats.judged }} 条 · 命中率
            {{ adviceStats.hit_rate == null ? '—' : adviceStats.hit_rate + '%' }} · T+5 平均
            {{ adviceStats.avg_d5 == null ? '—' : pct(adviceStats.avg_d5) }}
          </span>
          <span v-for="(bucket, action) in adviceStats.by_action" :key="action">
            {{ action }} {{ bucket.correct }}/{{ bucket.judged }}
          </span>
          <button class="btn ghost" :disabled="adviceBusy" @click="refreshScores">刷新打分</button>
        </div>
        <div v-if="advice.advice.rules?.portfolio?.flags?.length" class="advisor-flags">
          <span v-for="flag in advice.advice.rules?.portfolio?.flags" :key="flag">{{ flag }}</span>
        </div>
        <div class="advice-list">
          <article v-for="item in advice.advice.actions" :key="item.symbol">
            <header>
              <b :class="actionClass(item.action)">{{ item.action }}</b>
              {{ item.name }}
              <small>
                {{ item.symbol }}
                <template v-if="item.shares"> · {{ fmt(item.shares, 0) }} 股</template>
              </small>
            </header>
            <p class="sub-meta">
              {{ item.urgency }} · 置信度 {{ item.confidence }}
              <template v-if="item.adjustments.length"> · {{ item.adjustments.join('；') }}</template>
            </p>
            <ul>
              <li v-for="reason in item.reasons" :key="reason">{{ reason }}</li>
            </ul>
            <p v-if="item.invalidates_if" class="sub-meta">失效：{{ item.invalidates_if }}</p>
            <p v-if="item.evidence.length" class="sub-meta">证据：{{ item.evidence.join('；') }}</p>
            <p v-if="item.outcome" class="sub-meta">
              打分：{{ item.outcome.verdict }}
              <template v-if="item.outcome.d1_return != null"> · T+1 {{ pct(item.outcome.d1_return) }}</template>
              <template v-if="item.outcome.d5_return != null"> · T+5 {{ pct(item.outcome.d5_return) }}</template>
            </p>
          </article>
        </div>
        <p v-if="advice.advice.data_gaps.length" class="sub-meta">
          数据缺口：{{ advice.advice.data_gaps.join('；') }}
        </p>
        <p class="sub-meta">研究建议，不构成投资建议；只读，不自动成交。</p>
      </template>
      <p v-else-if="!adviceError" class="sub-meta">还没有建议。选好档位后点「生成建议」。</p>
    </section>

    <div v-if="positions.length" class="screen-table-wrap" style="margin-top: 12px">
      <table class="screen-table">
        <thead>
          <tr>
            <th>代码</th>
            <th>名称</th>
            <th>股数</th>
            <th>成本</th>
            <th>现价</th>
            <th>市值</th>
            <th>盈亏</th>
            <th>来源</th>
          </tr>
        </thead>
        <tbody>
          <tr
            class="screen-row"
            v-for="item in positions"
            :key="item.id"
            @click="emit('select', item.symbol)"
            @contextmenu.prevent="openContext(item, $event)"
          >
            <td class="mono">{{ item.symbol }}</td>
            <td>{{ item.name }}</td>
            <td>{{ fmt(item.shares, 0) }}</td>
            <td>{{ fmt(item.avg_cost) }}</td>
            <td>{{ fmt(item.price) }}</td>
            <td>{{ fmt(item.market_value, 0) }}</td>
            <td :class="(item.pnl_pct ?? 0) >= 0 ? 'up' : 'down'">{{ pct(item.pnl_pct) }}</td>
            <td class="sub-meta" style="margin: 0">{{ item.run_id ? `推演 #${item.run_id}` : '手工' }}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <div v-if="nav.length > 1" ref="container" class="paper-nav"></div>
    <div v-else-if="summary" class="loading" style="margin-top: 12px">
      还没有足够的历史交易日画出净值曲线。
    </div>

  </section>
</template>

<style scoped>
.advisor { margin-top: 14px; border: 1px solid rgba(127,127,127,.2); border-radius: 8px; padding: 12px; }
.advisor-head { display: flex; justify-content: space-between; gap: 12px; flex-wrap: wrap; align-items: flex-start; }
.advisor-head h4 { margin: 0 0 2px; }
.advisor-head h4 small { color: var(--muted, #8595aa); font-weight: 400; margin-left: 6px; }
.advisor-actions { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.advisor-summary { display: flex; flex-direction: column; gap: 2px; margin: 10px 0 6px; }
.advisor-summary small { color: var(--muted, #8595aa); }
.advisor-stats { display: flex; gap: 10px; flex-wrap: wrap; align-items: center; margin: 6px 0; font-size: .85em; color: var(--muted, #8595aa); }
.advisor-flags { display: flex; gap: 6px; flex-wrap: wrap; margin: 6px 0; }
.advisor-flags span { font-size: .8em; padding: 2px 8px; border-radius: 10px; background: rgba(200,120,60,.15); color: var(--warn); }
.advice-list { display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 10px; margin-top: 8px; }
.advice-list article { border: 1px solid rgba(127,127,127,.2); border-radius: 6px; padding: 10px; }
.advice-list header { display: flex; gap: 6px; align-items: baseline; }
.advice-list header small { color: var(--muted, #8595aa); }
.advice-list ul { margin: 6px 0; padding-left: 18px; }
.advice-list li { margin: 2px 0; }
</style>
