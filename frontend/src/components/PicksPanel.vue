<script setup lang="ts">
import { computed, onActivated, ref } from 'vue'
import { picksApi } from '../api'
import type { PickBatch, PickDay, PickHistory, PickHorizon } from '../picks'

const emit = defineEmits<{ (e: 'select', symbol: string): void }>()
const current = ref<PickBatch | null>(null)
const history = ref<PickHistory | null>(null)
const busy = ref(false)
const notice = ref('')
const error = ref('')
const complete = computed(() => history.value?.latest_complete)
const earliest = computed(() => history.value?.days.slice().reverse()
  .find(day => day.expected_t5 && day.picks.some(pick =>
    !pick.review || (pick.review.entry_status === 'filled' && pick.review.t5.status === 'pending'),
  ))?.expected_t5)

const groupLabels = { short: '短线', mid: '中线', long: '长线' }
const horizonLabels = { pending: '待验证', missing: '缺数据', complete: '已完成', not_applicable: '不适用' }
const entryLabels = { pending: '待验证', missing: '缺数据', filled: '模拟可成交', unfillable: '不可成交' }
const outcomeLabels = { correct: '正确', wrong: '错误', neutral: '中性' }
const gates: Record<string, string> = { open: '开放', selective: '选择性开放', closed: '关闭' }

function pct(value?: number | null, suffix = '%') {
  return value == null ? '—' : `${value > 0 ? '+' : ''}${value.toFixed(2)}${suffix}`
}
function score(horizon?: PickHorizon) {
  if (!horizon) return '待验证'
  if (horizon.status !== 'complete') {
    return [horizonLabels[horizon.status], horizon.reason].filter(Boolean).join(' · ')
  }
  const outcome = horizon.outcome ? ` · ${outcomeLabels[horizon.outcome]}` : ''
  return `收益 ${pct(horizon.return_pct)} · 超额 ${pct(horizon.excess_pct, ' 个百分点')}${outcome}`
}
function dayLabel(day: PickDay) {
  if (day.status !== 'generated') return '未生成'
  const total = day.summary.recommended
  return total ? `${total} 只` : '空清单'
}
async function sync(action?: 'generate' | 'review') {
  if (busy.value) return
  busy.value = true
  error.value = ''
  notice.value = ''
  try {
    if (action === 'generate') {
      const result = await picksApi.generate()
      notice.value = result.status === 'generated' ? `清单已就绪：${result.picks.length} 只` : result.reason
    } else if (action === 'review') {
      const result = await picksApi.refreshReviews()
      notice.value = `已刷新推荐结果，更新 ${result.updated} 条`
    }
    const [batch, recent] = await Promise.all([picksApi.current(), picksApi.history()])
    current.value = batch
    history.value = recent
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    busy.value = false
  }
}
onActivated(() => { void sync() })
</script>

<template>
  <section class="picks-panel">
    <header class="picks-header">
      <div>
        <h2>今日推荐</h2>
        <p>展示当前领先正式策略的信号与后续表现。手动生成，只验证下一交易日开盘，不追价、不下单。</p>
      </div>
      <div class="picks-actions">
        <button class="btn ghost" :disabled="busy" @click="sync('review')">刷新推荐结果</button>
        <button class="btn" :disabled="busy" @click="sync('generate')">生成当日清单</button>
      </div>
    </header>
    <p v-if="error" role="alert" class="picks-error">{{ error }}</p>
    <p v-if="notice" role="status">{{ notice }}</p>
    <p v-if="busy" role="status">正在处理…</p>

    <section class="picks-card">
      <h3>下一交易日早盘 <small v-if="current">{{ current.for_date ?? '交易日待确认' }}</small></h3>
      <p v-if="!current">暂无推荐数据。</p>
      <template v-else>
        <p class="muted">
          信号日 {{ current.trade_date }}
          <template v-if="current.ranking_batch_id"> · 排名批次 #{{ current.ranking_batch_id }}</template>
          <template v-if="current.fingerprint"> · 面板 {{ current.fingerprint.as_of }} / {{ current.fingerprint.digest }}</template>
          <template v-if="current.gate"> · 大盘闸门：{{ gates[current.gate.status] ?? current.gate.status }}（仅参考）</template>
        </p>
        <p v-if="!current.picks.length">
          {{ current.status === 'generated' ? '已生成 · 0 只' : '未生成' }} · {{ current.reason }}
        </p>
        <details v-for="pick in current.picks" :key="pick.id" class="picks-row">
          <summary>
            <b>{{ pick.rank }}. {{ pick.name }} {{ pick.symbol }}</b>
            <span>{{ pick.industry }}</span>
            <span>入场 {{ pick.entry_low.toFixed(2) }}–{{ pick.entry_high.toFixed(2) }}</span>
            <span>仓位上限 {{ pick.max_position_pct }}%</span>
          </summary>
          <p>失效：{{ pick.invalidation }} · 风险：{{ pick.risk }}</p>
          <p v-for="source in pick.sources" :key="source.strategy_id">
            {{ source.name }}（{{ groupLabels[source.horizon] }}）
            · 1 年超额年化 {{ pct(source.one_year_excess) }} / 2 年 {{ pct(source.two_year_excess) }}
            <br v-if="source.matches.length" />
            <span v-for="condition in source.matches" :key="`${condition.field}:${condition.op}:${condition.value}`" class="match">
              {{ condition.field }} {{ condition.op }} {{ condition.value }}（实测 {{ condition.observed }}）
            </span>
          </p>
          <button class="btn ghost" @click="emit('select', pick.symbol)">查看个股</button>
        </details>
      </template>
    </section>

    <section class="picks-card">
      <h3>最新完整 T+5 <small v-if="complete">{{ complete.for_date }} 入场</small></h3>
      <template v-if="complete">
        <p>
          判定日 {{ complete.expected_t5 }} · 完成 {{ complete.summary.t5_count }} 只
          · 平均超额 {{ pct(complete.summary.t5_excess_pct, ' 个百分点') }}
          · 正确 {{ complete.summary.correct }} / 错误 {{ complete.summary.wrong }} / 中性 {{ complete.summary.neutral }}
          · 命中率 {{ pct(complete.summary.hit_rate_pct) }}
        </p>
        <p v-if="complete.summary.sample_insufficient" class="muted">当日非中性样本不足 20 条，只展示结果。</p>
        <ul>
          <li v-for="pick in complete.picks" :key="pick.id">
            {{ pick.name }} {{ pick.symbol }}：{{ pick.review?.entry_status === 'filled' ? score(pick.review.t5) : pick.review?.reason }}
          </li>
        </ul>
      </template>
      <p v-else>暂无完整结果。<template v-if="earliest">最早待验证日期：{{ earliest }}。</template></p>
    </section>

    <section class="picks-card">
      <h3>近 10 个推荐日</h3>
      <p class="muted">按信号交易日排列；T+1 和 T+5 从信号日计。收益未扣费，超额以同区间沪深 300 为基准。</p>
      <p v-if="history" class="muted">
        T+5 已完成：正确 {{ history.recent_summary.correct }} / 错误 {{ history.recent_summary.wrong }}
        / 中性 {{ history.recent_summary.neutral }} · 命中率 {{ pct(history.recent_summary.hit_rate_pct) }}
        <template v-if="history.recent_summary.sample_insufficient"> · 样本不足</template>
      </p>
      <p v-if="!history?.days.length">暂无历史交易日。</p>
      <details v-for="day in history?.days" :key="day.trade_date" class="picks-row">
        <summary>
          <b>{{ day.trade_date }} → {{ day.for_date ?? '—' }}</b>
          <span>{{ dayLabel(day) }}</span>
          <template v-if="day.picks.length">
            <span>可成交 {{ day.summary.filled }} · 不可成交 {{ day.summary.unfillable }} · 待查 {{ day.summary.unknown_entry }}</span>
            <span>T+1 平均超额 {{ pct(day.summary.t1_excess_pct, 'pp') }}（{{ day.summary.t1_count }}）</span>
            <span>T+5 {{ day.summary.t5_count }}/{{ day.summary.filled }} {{ day.summary.t5_complete ? '完整' : '未完整' }}</span>
          </template>
          <span v-else>{{ day.reason }}</span>
        </summary>
        <div v-for="pick in day.picks" :key="pick.id" class="review-row">
          <button class="btn ghost" @click="emit('select', pick.symbol)">{{ pick.name }} {{ pick.symbol }}</button>
          <span>来源：{{ pick.sources.map(source => source.name).join('、') }}</span>
          <span>
            {{ pick.review ? entryLabels[pick.review.entry_status] : '待验证' }}
            <template v-if="pick.review?.entry_price != null"> · 开盘 {{ pick.review.entry_price.toFixed(2) }}</template>
            <template v-if="pick.review?.reason"> · {{ pick.review.reason }}</template>
          </span>
          <span>T+1 {{ score(pick.review?.t1) }}</span>
          <span>T+5 {{ score(pick.review?.t5) }}</span>
        </div>
      </details>
    </section>
  </section>
</template>

<style scoped>
.picks-panel { display: grid; gap: 1rem; padding: 1rem; }
.picks-header, .picks-actions, .picks-row summary, .review-row { display: flex; flex-wrap: wrap; align-items: center; gap: .6rem 1rem; }
.picks-header { justify-content: space-between; }
.picks-header h2, .picks-card h3 { margin: 0 0 .5rem; }
.picks-header p, .picks-card p { margin: .4rem 0; }
.picks-card { padding: 1rem; border: 1px solid var(--border); border-radius: 10px; }
.picks-row { border-top: 1px solid var(--border); padding: .55rem 0; }
.picks-row summary { cursor: pointer; }
.picks-row summary::before { content: '▸'; }
.picks-row[open] > summary::before { content: '▾'; }
.review-row { margin: .45rem 0 0 1rem; }
.muted, small { color: var(--muted); }
.match { display: inline-block; margin: .2rem .7rem .2rem 0; }
.picks-error { color: var(--down, #b42318); }
</style>
