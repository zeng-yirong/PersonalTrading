<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { api } from '../api'
import type { DailyReport, DailySentiment, DailyToday, TopicReportSummary } from '../types'

const day = ref<DailyToday | null>(null)
const selected = ref<DailyReport | null>(null)
const selectedReportId = ref('')
let reportRequest = 0
const loading = ref(false)
const generating = ref(false)
const error = ref('')
const stage = ref('')
const seconds = ref(0)
let source: EventSource | null = null
let ticker: ReturnType<typeof setInterval> | null = null
let startedAt = 0

const report = computed(() => selected.value ?? day.value?.report ?? null)
const marketBudget = computed(() => selected.value
  ? selected.value.market_budget
  : day.value?.market_budget)
const history = computed<TopicReportSummary[]>(() => day.value?.history ?? [])
const audit = computed(() => report.value?.number_audit ?? null)
const review = computed(() => report.value?.yesterday_review ?? day.value?.yesterday_review ?? null)
const sentiment = computed<DailySentiment | null>(
  () => selected.value?.snapshot?.sentiment ?? day.value?.sentiment ?? null,
)
const sentimentChart = computed(() => {
  const rows = (sentiment.value?.points ?? [])
    .filter((point) => Number.isFinite(Number(point.score)))
    .slice(-30)
  if (rows.length < 2) return null
  const width = 760
  const height = 190
  const left = 38
  const right = 14
  const top = 14
  const bottom = 26
  const innerW = width - left - right
  const innerH = height - top - bottom
  const x = (index: number) => left + (index / (rows.length - 1)) * innerW
  const y = (score: number) => top + ((100 - Math.max(0, Math.min(100, score))) / 100) * innerH
  const coords = rows.map((point, index) => ({
    x: x(index),
    y: y(Number(point.score)),
    score: Number(point.score),
    date: point.date,
  }))
  const line = coords.map((point, index) => `${index ? 'L' : 'M'}${point.x.toFixed(1)},${point.y.toFixed(1)}`).join(' ')
  const area = `${line} L${coords[coords.length - 1].x.toFixed(1)},${(top + innerH).toFixed(1)} L${coords[0].x.toFixed(1)},${(top + innerH).toFixed(1)} Z`
  const last = coords[coords.length - 1]
  return {
    width,
    height,
    line,
    area,
    last,
    rows,
    ticks: [0, 25, 50, 75, 100].map((value) => ({
      value,
      y: y(value),
    })),
    xLabels: [
      { x: coords[0].x, label: shortDate(rows[0].date) },
      { x: coords[Math.floor(rows.length / 2)].x, label: shortDate(rows[Math.floor(rows.length / 2)].date) },
      { x: last.x, label: shortDate(last.date) },
    ],
  }
})

onMounted(load)
onUnmounted(stop)

async function load() {
  loading.value = true
  error.value = ''
  try {
    day.value = await api.dailyToday()
  } catch (exc) {
    error.value = `日报读取失败：${messageOf(exc)}`
  } finally {
    loading.value = false
  }
}

async function openReport(event: Event) {
  const id = Number((event.target as HTMLSelectElement).value)
  const request = ++reportRequest
  if (!id) {
    selected.value = null
    return
  }
  try {
    const item = await api.dailyReport(id)
    if (request === reportRequest) selected.value = item
  } catch (exc) {
    if (request === reportRequest) error.value = `日报读取失败：${messageOf(exc)}`
  }
}

function start() {
  if (generating.value) return
  generating.value = true
  error.value = ''
  stage.value = '连接日报服务…'
  seconds.value = 0
  startedAt = Date.now()
  stopTicker()
  ticker = setInterval(() => {
    seconds.value = Math.floor((Date.now() - startedAt) / 1000)
  }, 1000)
  const force = Boolean(report.value)
  source = new EventSource(api.dailyStreamUrl(force))
  source.addEventListener('stage', (raw) => {
    const event = JSON.parse((raw as MessageEvent).data) as { message?: string }
    if (event.message) stage.value = event.message
  })
  source.addEventListener('done', (raw) => {
    const event = JSON.parse((raw as MessageEvent).data) as { result?: DailyReport }
    if (event.result) {
      reportRequest++
      selectedReportId.value = ''
      selected.value = null
      if (day.value) day.value.report = event.result
    }
    finish()
    void load()
  })
  source.addEventListener('error', (raw) => {
    try {
      const event = JSON.parse((raw as MessageEvent).data) as { message?: string }
      if (event.message) error.value = event.message
    } catch {
      /* normal close */
    }
    finish()
  })
}

function finish() {
  generating.value = false
  stage.value = ''
  stopTicker()
  source?.close()
  source = null
}

function stop() {
  source?.close()
  source = null
  stopTicker()
}

function stopTicker() {
  if (ticker) clearInterval(ticker)
  ticker = null
}

function cancel() {
  finish()
  error.value = '已取消本次日报生成。'
}

function messageOf(exc: unknown) {
  return exc instanceof Error ? exc.message : String(exc)
}

function pct(value?: number | null) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—'
  const n = Number(value)
  return `${n > 0 ? '+' : ''}${n.toFixed(2)}%`
}

function shortDate(value?: string | null) {
  if (!value) return '—'
  return String(value).slice(5)
}

function scoreClass(value?: string | null) {
  if (!value) return ''
  if (/热|亢奋|扩散|进攻|反转|多头/.test(value)) return 'up'
  if (/冰|退潮|防守|下跌/.test(value)) return 'down'
  return 'flat'
}

function shortState(value?: string | null) {
  const text = String(value || '—').split(/[，；。,]/)[0].trim()
  return text.length > 16 ? `${text.slice(0, 16)}…` : text
}
</script>

<template>
  <section class="daily-page">
    <div class="daily-head">
      <div>
        <div class="eyebrow">大盘 · 每日复盘</div>
        <h2>今日复盘</h2>
        <div class="sub-meta">总结今日、判断三态、看板块、给操作、说明日观察</div>
      </div>
      <div class="daily-actions">
        <select
          v-if="history.length"
          v-model="selectedReportId"
          class="daily-history"
          aria-label="历史日报"
          @change="openReport"
        >
          <option value="">最新</option>
          <option v-for="item in history" :key="item.id" :value="item.id">
            {{ item.as_of }} · {{ item.title }}
          </option>
        </select>
        <button v-if="!generating" class="btn primary" @click="start">
          {{ report ? '重新生成' : '生成今日复盘' }}
        </button>
        <button v-else class="btn ghost" @click="cancel">取消</button>
      </div>
    </div>

    <div v-if="generating" class="daily-progress">
      <span class="daily-dot" />
      {{ stage || '多智能体分析中…' }}
      <span class="sub-meta" style="margin: 0">{{ seconds }}s</span>
    </div>
    <div v-if="error" class="error-bar">{{ error }}</div>
    <div v-if="loading" class="sub-meta">读取日报中…</div>

    <section v-if="marketBudget" class="daily-chart-card daily-budget" aria-label="市场仓位控制">
      <div class="daily-chart-head">
        <div>
          <h3>市场仓位控制 <span class="badge">{{ marketBudget.label }}</span></h3>
          <div v-if="marketBudget.as_of" class="sub-meta">行情日期：{{ marketBudget.as_of }}</div>
        </div>
        <div>
          <span class="sub-meta">总仓位上限：</span>
          <strong class="daily-position">
            {{ marketBudget.cap_pct == null ? '无法判定' : `${marketBudget.cap_pct}%` }}
          </strong>
        </div>
      </div>
      <p v-if="marketBudget.raw_caps" class="sub-meta">
        确认前 v5 上限：上一交易日 {{ marketBudget.raw_caps[0] }}% · 当日 {{ marketBudget.raw_caps[1] }}%
      </p>
      <p v-if="marketBudget.state === 'unavailable'" class="sub-meta">
        {{ marketBudget.reasons.join('；') }}
      </p>
      <details v-else-if="marketBudget.reasons.length" class="daily-risks">
        <summary>判定依据</summary>
        <p v-for="(reason, index) in marketBudget.reasons" :key="index">{{ reason }}</p>
      </details>
      <p class="sub-meta">这是策略给出的市场风险上限，不是账户实际仓位，也不代表当日必然调仓。</p>
    </section>

    <template v-if="report">
      <div class="daily-hero">
        <div class="daily-hero-top">
          <div>
            <span class="badge">截至 {{ report.as_of }}</span>
            <span v-if="report.cached" class="badge">缓存</span>
            <span v-if="report.fallback" class="badge down">规则兜底</span>
            <span
              v-if="audit"
              class="badge"
              :class="audit.ok ? 'up' : 'down'"
            >数字核对 {{ Math.round(audit.ratio * 100) }}%</span>
            <span v-if="report.snapshot_digest" class="badge mono">面板 {{ report.snapshot_digest }}</span>
          </div>
          <span class="sub-meta" style="margin: 0">{{ report.model || '—' }}</span>
        </div>
        <div class="daily-summary">
          <div class="daily-label">今日总结</div>
          <p>{{ report.today_summary }}</p>
        </div>
      </div>

      <div class="daily-state-grid">
        <div class="daily-state-card market">
          <div class="daily-state-head"><span>大盘状态</span><strong>{{ shortState(report.market_state.state) }}</strong></div>
          <p>{{ report.market_state.text }}</p>
        </div>
        <div class="daily-state-card sentiment">
          <div class="daily-state-head"><span>情绪阶段</span><strong :class="scoreClass(report.sentiment_state.state)">{{ shortState(report.sentiment_state.state) }}</strong></div>
          <p>{{ report.sentiment_state.text }}</p>
        </div>
        <div class="daily-state-card style">
          <div class="daily-state-head"><span>当前风格</span><strong>{{ shortState(report.style_state.state) }}</strong></div>
          <p>{{ report.style_state.text }}</p>
        </div>
      </div>

      <div class="daily-chart-card">
        <div class="daily-chart-head">
          <div>
            <h3>情绪分走势</h3>
            <span class="sub-meta" style="margin: 0">
              近 {{ sentimentChart?.rows.length || 0 }} 个交易日 · 0–100 分
            </span>
          </div>
          <div class="daily-chart-now">
            <strong>{{ sentiment?.score ?? '—' }}</strong>
            <span>{{ sentiment?.stage || '情绪分' }}</span>
            <em v-if="sentiment?.change !== null && sentiment?.change !== undefined" :class="sentiment.change >= 0 ? 'up' : 'down'">
              {{ sentiment.change >= 0 ? '+' : '' }}{{ sentiment.change.toFixed(1) }}
            </em>
          </div>
        </div>
        <svg
          v-if="sentimentChart"
          class="daily-chart"
          :viewBox="`0 0 ${sentimentChart.width} ${sentimentChart.height}`"
          preserveAspectRatio="xMidYMid meet"
          role="img"
          aria-label="近 30 个交易日情绪分走势"
        >
          <defs>
            <linearGradient id="daily-sentiment-fill" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="var(--accent)" stop-opacity="0.24" />
              <stop offset="100%" stop-color="var(--accent)" stop-opacity="0.02" />
            </linearGradient>
          </defs>
          <g class="daily-chart-grid">
            <template v-for="tick in sentimentChart.ticks" :key="tick.value">
              <line
                :x1="38"
                :x2="sentimentChart.width - 14"
                :y1="tick.y"
                :y2="tick.y"
              />
              <text x="4" :y="tick.y + 3">{{ tick.value }}</text>
            </template>
          </g>
          <path :d="sentimentChart.area" fill="url(#daily-sentiment-fill)" />
          <path :d="sentimentChart.line" class="daily-chart-line" />
          <circle
            :cx="sentimentChart.last.x"
            :cy="sentimentChart.last.y"
            r="3.5"
            class="daily-chart-dot"
          />
          <text
            :x="sentimentChart.last.x"
            :y="Math.max(12, sentimentChart.last.y - 9)"
            text-anchor="end"
            class="daily-chart-value"
          >{{ sentimentChart.last.score.toFixed(1) }}</text>
          <g class="daily-chart-x">
            <text
              v-for="label in sentimentChart.xLabels"
              :key="label.label + label.x"
              :x="label.x"
              :y="sentimentChart.height - 7"
              text-anchor="middle"
            >{{ label.label }}</text>
          </g>
        </svg>
        <div v-else class="daily-chart-empty">暂无情绪序列，等面板补齐后显示。</div>
      </div>

      <div class="daily-grid">
        <div class="daily-card">
          <h3>板块分析</h3>
          <div class="daily-sector-cols">
            <div>
              <div class="daily-label">领涨</div>
              <div v-for="item in report.sectors.leaders.slice(0, 5)" :key="`l-${item.name}`" class="daily-sector-row">
                <span>{{ item.name }}</span><strong class="up">{{ pct(item.pct) }}</strong>
              </div>
            </div>
            <div>
              <div class="daily-label">领跌</div>
              <div v-for="item in report.sectors.laggards.slice(0, 5)" :key="`g-${item.name}`" class="daily-sector-row">
                <span>{{ item.name }}</span><strong class="down">{{ pct(item.pct) }}</strong>
              </div>
            </div>
          </div>
          <div class="daily-kv"><span>轮动</span><p>{{ report.sectors.rotation || '—' }}</p></div>
          <div class="daily-kv"><span>扩散</span><p>{{ report.sectors.diffusion || '—' }}</p></div>
          <div class="daily-kv"><span>连续性</span><p>{{ report.sectors.continuity || '—' }}</p></div>
        </div>

        <div class="daily-card">
          <h3>操作建议</h3>
          <div class="daily-position">{{ report.action.position_range }}</div>
          <div class="daily-kv"><span>买入</span><p>{{ report.action.buy.join('；') || '—' }}</p></div>
          <div class="daily-kv"><span>卖出/减仓</span><p>{{ report.action.sell.join('；') || '—' }}</p></div>
          <div class="daily-kv"><span>回避</span><p>{{ report.action.avoid.join('；') || '—' }}</p></div>
          <details v-if="report.risks?.length" class="daily-risks">
            <summary>风险（{{ report.risks.length }}）</summary>
            <p>{{ report.risks.join('；') }}</p>
          </details>
        </div>
      </div>

      <div class="daily-card">
        <h3>明日观察</h3>
        <div v-for="(item, index) in report.watching" :key="index" class="daily-watch">
          <span class="badge" :class="item.kind === 'prediction' ? 'up' : ''">
            {{ item.kind === 'prediction' ? '预测' : '触发' }}
          </span>
          <span>{{ item.text }}</span>
          <span class="mono sub-meta" style="margin: 0">{{ item.metric }} {{ item.op }} {{ item.value }}</span>
        </div>
      </div>

      <details v-if="report.agents?.length" class="daily-details">
        <summary>多智能体角色（{{ report.agents.length }}）</summary>
        <div class="daily-agent-grid">
          <div v-for="agent in report.agents" :key="agent.role" class="daily-agent">
            <strong>{{ agent.label }}</strong>
            <span class="badge" :class="agent.status === 'ok' ? 'up' : 'down'">{{ agent.status === 'ok' ? '完成' : '失败' }}</span>
            <p>{{ agent.summary || agent.error || '—' }}</p>
          </div>
        </div>
      </details>

      <details v-if="report.data_gaps?.length" class="daily-details">
        <summary>数据缺口（{{ report.data_gaps.length }}）</summary>
        <ul><li v-for="gap in report.data_gaps" :key="gap">{{ gap }}</li></ul>
      </details>

      <div class="daily-card daily-yesterday">
        <h3>昨日观察对照</h3>
        <div class="daily-yesterday-head">
          <span class="badge">{{ review?.status || '待验证' }}</span>
          <span class="sub-meta" style="margin: 0">
            {{ review?.as_of || '—' }} → {{ review?.evaluated_as_of || '待验证' }}
          </span>
          <span v-if="review?.accuracy.total" class="sub-meta" style="margin: 0">
            预测命中 {{ review.accuracy.hits }} / {{ review.accuracy.total }}
            <template v-if="review.accuracy.rate !== null">（{{ review.accuracy.rate }}%）</template>
          </span>
          <span v-if="review?.accuracy.trigger_total" class="sub-meta" style="margin: 0">
            触发 {{ review.accuracy.triggered }} / {{ review.accuracy.trigger_total }}
          </span>
        </div>
        <div v-if="review?.signals?.length" class="daily-review-list">
          <div v-for="(signal, index) in review.signals" :key="index" class="daily-review-row">
            <span class="badge" :class="signal.status === '兑现' || signal.status === '已触发' ? 'up' : signal.status === '落空' || signal.status === '未触发' ? 'down' : ''">
              {{ signal.status }}
            </span>
            <span>{{ signal.signal }}</span>
            <span v-if="signal.actual !== null && signal.actual !== undefined" class="sub-meta" style="margin: 0">实际 {{ signal.actual }}</span>
          </div>
        </div>
        <div v-else class="sub-meta" style="margin: 0">昨日没有可判定的观察信号，或还没有下一交易日。</div>
      </div>
    </template>

    <div v-else-if="!loading" class="daily-empty">
      <strong>今天还没有复盘</strong>
      <p>生成后会得到：今日总结、大盘/情绪/风格三块状态、板块分析、操作建议、明日观察；昨日观察对照放在最后。</p>
      <button class="btn primary" @click="start">生成今日复盘</button>
    </div>
  </section>
</template>

<style scoped>
.daily-page { width: 100%; margin: 0; padding: 0 0 40px; box-sizing: border-box; }
.daily-head { display: flex; justify-content: space-between; gap: 16px; align-items: flex-start; flex-wrap: wrap; margin-bottom: 14px; }
.daily-head h2 { margin: 2px 0 4px; font-size: 22px; }
.daily-actions { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.daily-history { max-width: 230px; padding: 6px 8px; border: 1px solid var(--border); border-radius: 7px; background: var(--bg-soft); color: var(--text); font: inherit; font-size: 11px; }
.daily-progress { display: flex; align-items: center; gap: 8px; margin: 8px 0; padding: 8px 10px; border-radius: 8px; background: var(--accent-soft); color: var(--accent-text); font-size: 12px; }
.daily-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--accent); animation: pulse 1.2s infinite; }
@keyframes pulse { 50% { opacity: .3; } }
.daily-hero, .daily-card, .daily-state-card { border: 1px solid var(--border-soft); border-radius: 10px; background: var(--panel); }
.daily-hero { padding: 12px 14px; background: var(--bg-soft); }
.daily-hero-top { display: flex; justify-content: space-between; gap: 8px; align-items: baseline; flex-wrap: wrap; }
.daily-summary { margin-top: 10px; }
.daily-summary p { margin: 5px 0 0; line-height: 1.7; font-size: 13px; }
.daily-label { color: var(--muted); font-size: 10px; font-weight: 700; letter-spacing: .08em; text-transform: uppercase; }
.daily-state-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; margin-top: 10px; }
.daily-state-card { padding: 10px 12px; border-left: 3px solid var(--accent); }
.daily-state-card.market { border-left-color: #2563eb; }
.daily-state-card.sentiment { border-left-color: #d97706; }
.daily-state-card.style { border-left-color: #16a34a; }
.daily-state-head { display: flex; justify-content: space-between; gap: 8px; align-items: baseline; font-size: 12px; }
.daily-state-head span { color: var(--muted); }
.daily-state-head strong { font-size: 15px; }
.daily-state-head strong.up, .daily-sector-row .up { color: var(--up, #16a34a); }
.daily-state-head strong.down, .daily-sector-row .down { color: var(--down, #dc2626); }
.daily-state-card p { margin: 6px 0 0; color: var(--muted); font-size: 11px; line-height: 1.55; }
.daily-chart-card { margin-top: 10px; padding: 10px 14px 6px; border: 1px solid var(--border-soft); border-radius: 10px; background: var(--panel); }
.daily-chart-head { display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; flex-wrap: wrap; }
.daily-chart-head h3 { margin: 0 0 2px; font-size: 14px; }
.daily-budget { padding-bottom: 10px; }
.daily-budget p.sub-meta { margin: 6px 0 0; }
.daily-chart-now { display: flex; gap: 7px; align-items: baseline; }
.daily-chart-now strong { font-size: 22px; }
.daily-chart-now span { color: var(--muted); font-size: 11px; }
.daily-chart-now em { font-style: normal; font-size: 11px; }
.daily-chart { display: block; width: 100%; height: 190px; margin-top: 4px; }
.daily-chart-grid line { stroke: var(--border-soft); stroke-width: 1; }
.daily-chart-grid text { fill: var(--muted); font-size: 9px; }
.daily-chart-line { fill: none; stroke: var(--accent); stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
.daily-chart-dot { fill: var(--accent); }
.daily-chart-value { fill: var(--accent-text); font-size: 11px; font-weight: 700; }
.daily-chart-x text { fill: var(--muted); font-size: 9px; }
.daily-chart-empty { padding: 24px 4px; color: var(--muted); font-size: 11px; }
.daily-grid { display: grid; grid-template-columns: 1.15fr .85fr; gap: 10px; margin-top: 10px; }
.daily-card { padding: 12px 14px; margin-top: 10px; }
.daily-card h3 { margin: 0 0 8px; font-size: 14px; }
.daily-sector-cols { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.daily-sector-row { display: flex; justify-content: space-between; gap: 8px; padding: 3px 0; border-bottom: 1px dotted var(--border-soft); font-size: 11px; }
.daily-kv { display: flex; gap: 8px; margin-top: 6px; font-size: 11px; }
.daily-kv span { min-width: 54px; color: var(--muted); }
.daily-kv p { margin: 0; line-height: 1.5; }
.daily-position { display: inline-block; padding: 3px 10px; border-radius: 999px; background: var(--accent-soft); color: var(--accent-text); font-weight: 700; font-size: 16px; }
.daily-risks { margin-top: 10px; padding-top: 8px; border-top: 1px dashed var(--border-soft); font-size: 11px; }
.daily-risks summary { cursor: pointer; color: var(--muted); }
.daily-risks p { margin: 4px 0 0; color: var(--muted); }
.daily-watch { display: flex; gap: 8px; align-items: baseline; flex-wrap: wrap; padding: 5px 0; border-bottom: 1px dotted var(--border-soft); font-size: 11px; }
.daily-details { margin-top: 10px; padding: 9px 12px; border: 1px solid var(--border-soft); border-radius: 8px; background: var(--bg-soft); font-size: 11px; }
.daily-details summary { cursor: pointer; color: var(--muted); }
.daily-details ul { margin: 6px 0 0; padding-left: 18px; }
.daily-agent-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; margin-top: 8px; }
.daily-agent { padding: 8px; border: 1px solid var(--border-soft); border-radius: 7px; background: var(--panel); }
.daily-agent p { margin: 5px 0 0; color: var(--muted); line-height: 1.5; }
.daily-yesterday { border-left: 3px solid var(--muted); }
.daily-yesterday-head { display: flex; gap: 8px; align-items: baseline; flex-wrap: wrap; }
.daily-review-list { margin-top: 8px; }
.daily-review-row { display: flex; gap: 8px; align-items: baseline; flex-wrap: wrap; padding: 3px 0; border-bottom: 1px dotted var(--border-soft); font-size: 11px; }
.daily-empty { margin-top: 18px; padding: 24px; border: 1px dashed var(--border); border-radius: 10px; text-align: center; }
.daily-empty p { max-width: 560px; margin: 8px auto 14px; color: var(--muted); font-size: 12px; line-height: 1.6; }
@media (max-width: 860px) {
  .daily-state-grid, .daily-grid, .daily-agent-grid { grid-template-columns: 1fr; }
  .daily-sector-cols { grid-template-columns: 1fr; }
}
</style>
