<script setup lang="ts">
import { computed } from 'vue'
import type { DailyMarketBudget, DailyMarketBudgetPoint } from '../types'

const props = defineProps<{
  budget: DailyMarketBudget | null
  series: DailyMarketBudgetPoint[]
}>()

const chart = computed(() => {
  const rows = props.series.filter((point) => Number.isFinite(Number(point.cap_pct)))
  if (rows.length < 2) return null
  const width = 760
  const height = 130
  const left = 30
  const right = 12
  const top = 10
  const bottom = 20
  const innerW = width - left - right
  const innerH = height - top - bottom
  const x = (index: number) => left + (index / (rows.length - 1)) * innerW
  const y = (cap: number) => top + ((100 - Math.max(0, Math.min(100, cap))) / 100) * innerH
  const coords = rows.map((point, index) => ({
    x: x(index),
    y: y(Number(point.cap_pct)),
    cap: Number(point.cap_pct),
    date: point.date,
  }))
  const line = coords.map((point, index) => `${index ? 'L' : 'M'}${point.x.toFixed(1)},${point.y.toFixed(1)}`).join(' ')
  const area = `${line} L${coords[coords.length - 1].x.toFixed(1)},${(top + innerH).toFixed(1)} L${coords[0].x.toFixed(1)},${(top + innerH).toFixed(1)} Z`
  const last = coords[coords.length - 1]
  const middle = coords[Math.floor(rows.length / 2)]
  return {
    width,
    height,
    line,
    area,
    last,
    rows,
    ticks: [0, 50, 100].map((value) => ({ value, y: y(value) })),
    xLabels: [
      { x: coords[0].x, label: shortDate(rows[0].date) },
      { x: middle.x, label: shortDate(middle.date) },
      { x: last.x, label: shortDate(last.date) },
    ],
  }
})

function shortDate(value?: string | null) {
  if (!value) return '—'
  return String(value).slice(5)
}
</script>

<template>
  <section v-if="budget" class="daily-chart-card market-budget" aria-label="市场仓位控制">
    <div class="daily-chart-head">
      <div>
        <h3>市场仓位控制 <span class="badge">{{ budget.label }}</span></h3>
        <div v-if="budget.as_of" class="sub-meta">行情日期：{{ budget.as_of }}</div>
      </div>
      <div>
        <span class="sub-meta">下一交易日仓位上限：</span>
        <strong class="daily-position">
          {{ budget.cap_pct == null ? '无法判定' : `${budget.cap_pct}%` }}
        </strong>
      </div>
    </div>
    <p v-if="budget.raw_caps" class="sub-meta">
      确认前 v5 上限：上一交易日 {{ budget.raw_caps[0] }}% · 当日 {{ budget.raw_caps[1] }}%
    </p>
    <div v-if="chart" class="budget-chart-block">
      <div class="budget-chart-head">
        <span>仓位上限每日变化</span>
        <span class="sub-meta" style="margin: 0">近 {{ chart.rows.length }} 个交易日</span>
      </div>
      <svg
        class="budget-chart"
        :viewBox="`0 0 ${chart.width} ${chart.height}`"
        preserveAspectRatio="xMidYMid meet"
        role="img"
        aria-label="仓位上限每日变化"
      >
        <defs>
          <linearGradient id="budget-cap-fill" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="var(--accent)" stop-opacity="0.2" />
            <stop offset="100%" stop-color="var(--accent)" stop-opacity="0.02" />
          </linearGradient>
        </defs>
        <g class="daily-chart-grid">
          <template v-for="tick in chart.ticks" :key="tick.value">
            <line :x1="30" :x2="chart.width - 12" :y1="tick.y" :y2="tick.y" />
            <text x="2" :y="tick.y + 3">{{ tick.value }}%</text>
          </template>
        </g>
        <path :d="chart.area" fill="url(#budget-cap-fill)" />
        <path :d="chart.line" class="daily-chart-line" />
        <circle :cx="chart.last.x" :cy="chart.last.y" r="3" class="daily-chart-dot" />
        <text
          :x="chart.last.x"
          :y="Math.max(10, chart.last.y - 8)"
          text-anchor="end"
          class="daily-chart-value"
        >{{ chart.last.cap }}%</text>
        <g class="daily-chart-x">
          <text
            v-for="label in chart.xLabels"
            :key="label.label + label.x"
            :x="label.x"
            :y="chart.height - 5"
            text-anchor="middle"
          >{{ label.label }}</text>
        </g>
      </svg>
    </div>
    <p v-else class="sub-meta">暂无历史仓位序列。</p>
    <p v-if="budget.state === 'unavailable'" class="sub-meta">
      {{ budget.reasons.join('；') }}
    </p>
    <details v-else-if="budget.reasons.length" class="daily-risks">
      <summary>判定依据</summary>
      <p v-for="(reason, index) in budget.reasons" :key="index">{{ reason }}</p>
    </details>
    <p class="sub-meta">按行情日收盘计算，供下一交易日控制新开/加仓；不是账户实际仓位，也不代表必须调到该仓位。</p>
  </section>

  <section v-else class="daily-chart-card market-budget" aria-label="市场仓位控制">
    <div class="daily-chart-head">
      <h3>市场仓位控制</h3>
      <span class="sub-meta" style="margin: 0">暂无仓位数据</span>
    </div>
    <p class="sub-meta">请刷新页面，或确认行情面板已经同步。</p>
  </section>
</template>

<style scoped>
.daily-chart-card { margin-top: 10px; padding: 10px 14px 6px; border: 1px solid var(--border-soft); border-radius: 10px; background: var(--panel); }
.daily-chart-head { display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; flex-wrap: wrap; }
.daily-chart-head h3 { margin: 0 0 2px; font-size: 14px; }
.daily-position { display: inline-block; padding: 3px 10px; border-radius: 999px; background: var(--accent-soft); color: var(--accent-text); font-weight: 700; font-size: 16px; }
.market-budget { padding-bottom: 10px; }
.market-budget p.sub-meta { margin: 6px 0 0; }
.budget-chart-block { margin-top: 8px; padding-top: 7px; border-top: 1px dashed var(--border-soft); }
.budget-chart-head { display: flex; justify-content: space-between; gap: 8px; align-items: baseline; color: var(--muted); font-size: 11px; }
.budget-chart { display: block; width: 100%; height: 140px; margin-top: 2px; }
.daily-chart-grid line { stroke: var(--border-soft); stroke-width: 1; }
.daily-chart-grid text { fill: var(--muted); font-size: 9px; }
.daily-chart-line { fill: none; stroke: var(--accent); stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
.daily-chart-dot { fill: var(--accent); }
.daily-chart-value { fill: var(--accent-text); font-size: 11px; font-weight: 700; }
.daily-chart-x text { fill: var(--muted); font-size: 9px; }
.daily-risks { margin-top: 10px; padding-top: 8px; border-top: 1px dashed var(--border-soft); font-size: 11px; }
.daily-risks summary { cursor: pointer; color: var(--muted); }
.daily-risks p { margin: 4px 0 0; color: var(--muted); }
</style>
