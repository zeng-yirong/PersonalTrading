<script setup lang="ts">
import { computed, onActivated, ref } from 'vue'
import { api, picksApi } from '../api'
import type { DailyToday } from '../types'
import type { PickBatch } from '../picks'

const props = defineProps<{ marketAsOf: string }>()
const emit = defineEmits<{ (e: 'daily'): void; (e: 'picks'): void }>()
const daily = ref<DailyToday | null>(null)
const picks = ref<PickBatch | null>(null)
const loading = ref(false)
const reportError = ref(false)
const picksError = ref(false)

const budget = computed(() => daily.value?.market_budget)
const report = computed(() => daily.value?.report)
const marketDate = computed(() => props.marketAsOf || daily.value?.as_of || null)
const summary = computed(() => report.value?.today_summary?.trim() ?? '')
const picksStatus = computed(() => {
  if (!picks.value) return '尚无推荐清单'
  if (picks.value.status === 'not_ready') return '数据未就绪'
  if (picks.value.status === 'not_generated') return '尚未生成'
  return picks.value.picks.length ? `已生成 · ${picks.value.picks.length} 只候选` : '已生成 · 无符合条件的股票'
})

async function load() {
  if (loading.value) return
  loading.value = true
  reportError.value = false
  picksError.value = false
  try {
    await Promise.all([
      api.dailyToday().then(data => { daily.value = data }).catch(() => { daily.value = null; reportError.value = true }),
      picksApi.current().then(data => { picks.value = data }).catch(() => { picks.value = null; picksError.value = true }),
    ])
  } finally {
    loading.value = false
  }
}

onActivated(load)
</script>

<template>
  <section class="workbench-page today-panel">
    <header class="workbench-head">
      <div>
        <p class="workbench-kicker">今日</p>
        <h2>今日简报</h2>
        <p class="workbench-meta">行情数据截至 {{ marketDate ?? '未知' }}</p>
      </div>
      <button class="btn" type="button" :disabled="loading" @click="load">
        {{ loading ? '读取中…' : '刷新简报' }}
      </button>
    </header>

    <section class="workbench-surface today-review">
      <h3>今日复盘</h3>
      <p v-if="reportError" class="error-bar" role="status">暂时无法读取复盘状态。</p>
      <template v-else-if="report">
        <p class="sub-meta">
          报告数据日 {{ report.as_of }}<template v-if="report.fallback"> · 规则兜底</template>
          <template v-if="marketDate && report.as_of < marketDate"> · 早于当前行情数据</template>
        </p>
        <p v-if="summary" class="today-summary">{{ summary }}</p>
        <p v-else class="sub-meta">该报告无摘要。</p>
      </template>
      <p v-else class="sub-meta">{{ loading ? '正在读取已有报告…' : '尚未生成复盘报告。' }}</p>
      <button class="btn ghost" type="button" @click="emit('daily')">打开完整复盘</button>
    </section>

    <div class="today-overview">
    <section v-if="budget" class="workbench-surface today-block">
      <h3>市场仓位上限</h3>
      <p class="today-cap">{{ budget.cap_pct == null ? '不可用' : `${budget.cap_pct}%` }}</p>
      <p class="sub-meta">预算数据日 {{ budget.as_of || '未知' }} · 上限不等于建议持仓</p>
      <p v-if="marketDate && budget.as_of && budget.as_of < marketDate" class="warning-bar" role="status">
        预算日期早于行情数据日。
      </p>
    </section>

    <section class="workbench-surface today-block">
      <h3>今日推荐</h3>
      <p v-if="picksError" class="error-bar" role="status">暂时无法读取推荐状态。</p>
      <p v-else class="sub-meta">
        {{ loading && !picks ? '正在读取推荐状态…' : picksStatus }}
        <template v-if="picks?.trade_date"> · 信号日 {{ picks.trade_date }}</template>
        <template v-if="picks?.for_date"> · 目标日 {{ picks.for_date }}</template>
      </p>
      <button class="btn ghost" type="button" @click="emit('picks')">打开推荐清单</button>
    </section>
    </div>
  </section>
</template>

<style scoped>
.today-overview {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 280px), 1fr));
  gap: 16px;
}
.today-review { border-top: 2px solid var(--accent); }
.today-panel h3 { margin: 0; }
.today-cap {
  margin: 8px 0 0;
  font-size: 24px;
  font-weight: 650;
  font-variant-numeric: tabular-nums;
}
.today-summary {
  margin: 16px 0;
  font-size: 15px;
  line-height: 1.8;
  white-space: pre-line;
  overflow-wrap: anywhere;
  text-align: justify;
}
</style>
