<script setup lang="ts">
import { nextTick, onActivated, ref } from 'vue'
import { api, picksApi } from '../api'
import type { PickAgent, PickBatch, PickHistory, PickItem, PickIntent } from '../picks'
import type { ScreenField } from '../types'

const emit = defineEmits<{
  (e: 'select', pick: { symbol: string; name: string; date?: string }): void
  (e: 'ready'): void
}>()
const current = ref<PickBatch | null>(null)
const history = ref<PickHistory | null>(null)
const pending = ref<'load' | 'generate' | null>(null)
const notice = ref('')
const generationError = ref('')
const currentError = ref('')
const historyError = ref('')
const hasLoaded = ref(false)
const historyOpen = ref(false)
const historyTable = ref<HTMLDivElement | null>(null)
const groupLabels = { short: '短线', mid: '中线', long: '长线' }
const fields = ref<Record<string, ScreenField>>({})

function primarySource(pick: PickItem) {
  return pick.sources.find(source => source.strategy_id === pick.primary_strategy_id) ?? pick.sources[0]
}
function operationMode(pick: PickItem) {
  const source = primarySource(pick)
  return (source && groupLabels[source.horizon]) || '未记录'
}
function entryRange(pick: PickItem) {
  return `${pick.entry_low.toFixed(2)}–${pick.entry_high.toFixed(2)} 元`
}
function displayValue(value: unknown, unit = ''): string {
  if (Array.isArray(value)) return value.map(item => displayValue(item, unit)).join('、')
  if (typeof value === 'number') return `${value.toLocaleString('zh-CN', { maximumFractionDigits: 4 })}${unit}`
  return value == null ? '—' : String(value)
}
function conditionText(condition: PickItem['sources'][number]['matches'][number]) {
  const field = fields.value[condition.field]
  const op = condition.op === '<=' ? '≤' : condition.op === '>=' ? '≥' : condition.op
  return `${field?.label ?? condition.field} ${op} ${displayValue(condition.value, field?.unit)}（实测 ${displayValue(condition.observed, field?.unit)}）`
}
async function loadFields() {
  if (Object.keys(fields.value).length) return
  try {
    const catalog = await api.screenerFields()
    fields.value = Object.fromEntries(catalog.fields.map(field => [field.name, field]))
  } catch {
    // Keep saved evidence visible with its raw field identifiers.
  }
}

function pct(value?: number | null, suffix = '%') {
  return value == null ? '—' : `${value > 0 ? '+' : ''}${value.toFixed(2)}${suffix}`
}
function agentJudged(agent?: PickAgent | null) {
  return agent?.status === 'ok' || agent?.status === 'partial'
}
function intentTone(intent?: PickIntent) {
  if (!intent) return 'unknown'
  if (intent.action === '买入') return 'buy'
  if (intent.action === '观察') return 'watch'
  if (intent.action === '放弃') return 'abandon'
  return 'unknown'
}
function batchLabel(batch: PickBatch) {
  if (batch.status === 'not_ready') return '数据未就绪'
  if (batch.status === 'not_generated') return '未生成'
  return batch.picks.length ? `推荐 ${batch.picks.length} 只` : '已生成 · 无符合条件的股票'
}
function errorMessage(exc: unknown) {
  return exc instanceof Error ? exc.message : String(exc)
}
function historyAction(pick: PickItem | null) {
  if (!pick) return '未生成'
  const action = pick.intent?.action
  return action && action !== '未评估' ? `${action} · ${operationMode(pick)}` : operationMode(pick)
}
function dayAverageReturn(day: PickBatch) {
  const values = day.picks
    .map(pick => pick.since_return_pct)
    .filter((value): value is number => value !== null && value !== undefined && Number.isFinite(value))
  if (!values.length) return null
  return values.reduce((sum, value) => sum + value, 0) / values.length
}
async function sync(action: 'load' | 'generate' | 'force' = 'load') {
  if (pending.value) return
  pending.value = action === 'load' ? 'load' : 'generate'
  generationError.value = ''
  currentError.value = ''
  historyError.value = ''
  notice.value = ''
  try {
    if (action !== 'load') {
      try {
        const result = await picksApi.generate(action === 'force')
        if (result.status === 'not_ready') notice.value = result.reason
        else if (result.cached) notice.value = '当天清单已存在，直接复用（没有重新生成）'
        else notice.value = `已生成 ${result.picks?.length ?? 0} 只`
      } catch (exc) {
        generationError.value = errorMessage(exc)
      }
    }
    await Promise.all([
      picksApi.current().then(batch => { current.value = batch }).catch(exc => { currentError.value = errorMessage(exc) }),
      picksApi.history().then(recent => { history.value = recent }).catch(exc => { historyError.value = errorMessage(exc) }),
    ])
    hasLoaded.value = true
  } finally {
    pending.value = null
    await nextTick()
    emit('ready')
  }
}
onActivated(() => { void sync(); void loadFields() })

function captureView() {
  return { open: historyOpen.value, left: historyTable.value?.scrollLeft ?? 0 }
}

async function restoreView(view?: ReturnType<typeof captureView>, date?: string) {
  if (view) historyOpen.value = view.open
  else if (date && date !== current.value?.trade_date) historyOpen.value = true
  await nextTick()
  const table = historyTable.value
  if (table && view) table.scrollLeft = view.left
  if (!view && date) {
    const column = Array.from(table?.querySelectorAll<HTMLElement>('[data-pick-date]') ?? [])
      .find(cell => cell.dataset.pickDate === date)
    if (table && column) table.scrollLeft += column.getBoundingClientRect().left - table.getBoundingClientRect().left
    const anchor = column ?? (date === current.value?.trade_date ? currentCard.value : table)
    anchor?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }
  return hasLoaded.value
}

const currentCard = ref<HTMLElement | null>(null)
defineExpose({ captureView, restoreView })
</script>

<template>
  <section class="picks-panel">
    <header class="picks-header">
      <div>
        <h2>今日推荐</h2>
        <p>观察和正式策略均可参加，按近一年收益中位数取第一名；再由 Agent 对该策略选出的候选逐股判断买入、观察或放弃，仓位与配额仍由固定规则决定。手动生成，不自动下单。</p>
      </div>
    </header>

    <section ref="currentCard" class="picks-card">
      <div class="batch-header">
        <div>
          <h3>{{ current?.target_is_today ? '今日早盘' : '下一交易日早盘' }} <span v-if="current" class="target-date">{{ current.for_date ?? '目标日期待确认' }}</span></h3>
          <p v-if="current" class="muted">信号日 {{ current.trade_date }}（收盘数据） · <span class="batch-status">{{ batchLabel(current) }}</span></p>
          <p v-if="current?.agent" class="agent-summary">
            <b>Agent 逐股判断：</b>
            <template v-if="agentJudged(current.agent)">
              {{ current.agent.pool }} 只候选 → 买入 {{ current.agent.buy }} · 观察 {{ current.agent.watch }} · 放弃 {{ current.agent.abandon }}<template v-if="current.agent.unassessed"> · 未评估 {{ current.agent.unassessed }}</template>
              <span class="muted">（{{ current.agent.model || '模型未记录' }}）</span>
            </template>
            <template v-else>
              <span class="warn">本次没有可用的逐股判断（{{ current.agent.reason || '原因未记录' }}）</span>
              ，清单按名次保留，每只标为「未评估」。
            </template>
          </p>
        </div>
        <div class="batch-actions">
          <button class="btn" :disabled="pending !== null" @click="sync('generate')">
            {{ pending === 'generate' ? '正在生成清单…' : (current?.picks.length ? '复用当天清单' : '生成推荐清单') }}
          </button>
          <button v-if="current?.picks.length" class="btn ghost" :disabled="pending !== null"
                  title="忽略当天缓存，重新调用模型" @click="sync('force')">强制重算</button>
        </div>
      </div>
      <p v-if="current?.degraded" role="status" class="picks-degraded">{{ current.degraded }}</p>
      <p v-if="pending === 'load'" role="status" class="muted">正在加载推荐清单…</p>
      <p v-if="generationError" role="alert" class="picks-error">清单生成请求失败：{{ generationError }}</p>
      <p v-if="notice && notice !== current?.reason" role="status">{{ notice }}</p>
      <p v-if="currentError" role="alert" class="picks-error">
        当前清单加载失败：{{ currentError }}<template v-if="current">（下方为上次加载的清单）</template>
      </p>
      <p v-else-if="hasLoaded && !current" class="muted">暂无推荐数据。</p>
      <p v-if="current && !current.picks.length && current.reason" class="muted">{{ current.reason }}</p>
      <div v-if="current?.picks.length" class="stock-list">
        <article v-for="pick in current.picks" :key="pick.id" class="stock-card">
          <div class="stock-header">
            <h4>{{ pick.rank }}. {{ pick.name }} <span class="muted">{{ pick.symbol }}</span></h4>
            <span v-if="pick.intent" class="intent-badge" :class="intentTone(pick.intent)">{{ pick.intent.action }}</span>
            <span class="mode">{{ operationMode(pick) }}</span>
            <span v-if="pick.industry" class="muted">{{ pick.industry }}</span>
            <button class="btn ghost stock-open" :aria-label="`查看个股：${pick.name} ${pick.symbol}`" @click="emit('select', { symbol: pick.symbol, name: pick.name, date: current?.trade_date })">查看个股</button>
          </div>
          <details class="pick-details">
            <summary>查看详情</summary>
            <p v-if="pick.intent" class="agent-intent" :class="intentTone(pick.intent)">
              <template v-if="pick.intent.action !== '未评估'">
                优先级 {{ pick.intent.priority }} · {{ pick.intent.reason }}
                <span v-if="pick.intent.evidence.length" class="muted">（引用 {{ pick.intent.evidence.join('、') }}）</span>
                <span v-if="pick.intent.invalid" class="muted"> · 失效条件：{{ pick.intent.invalid }}</span>
              </template>
              <template v-else>{{ pick.intent.reason }}</template>
            </p>
            <p>
              <b>推荐理由：</b>
              <template v-if="primarySource(pick)">
                主策略「{{ primarySource(pick)?.name }}」
                <span v-if="pick.sources.length > 1" class="muted"> · 另有 {{ pick.sources.length - 1 }} 条策略命中</span>
              </template>
              <span v-else class="muted">未记录策略来源</span>
            </p>
            <ul v-if="primarySource(pick)?.matches.length" class="evidence">
              <li v-for="(condition, index) in primarySource(pick)?.matches.slice(0, 2)" :key="index">{{ conditionText(condition) }}</li>
            </ul>
            <div class="operation">
              <p><b>入场建议：</b>只看目标交易日开盘</p>
              <p>入场区间 <strong>{{ entryRange(pick) }}</strong> · 参考仓位上限 <strong>{{ pick.max_position_pct }}%</strong></p>
              <p class="muted">开盘价在区间内（含边界）且可买入时，可考虑按策略入场；否则跳过，不追价，不等盘中回落。</p>
            </div>
            <div class="strategy-detail">
              <h5>策略明细与风险</h5>
              <ul v-if="pick.sources.length" class="evidence">
                <li v-for="source in pick.sources" :key="source.strategy_id">
                  <b>{{ source.name }}</b>（{{ groupLabels[source.horizon] }}）
                  · 策略库历史回测：1 年超额年化 {{ pct(source.one_year_excess) }} / 2 年 {{ pct(source.two_year_excess) }}
                  <span v-if="source.one_year_median_return != null">（中位数）</span>
                  <div v-if="source.matches.length">{{ source.matches.map(conditionText).join('；') }}</div>
                  <div v-else>未记录逐项命中条件。</div>
                </li>
              </ul>
              <p v-else class="muted">未记录策略来源。</p>
              <p v-if="pick.risk" class="muted">{{ pick.risk }}</p>
            </div>
          </details>
        </article>
      </div>
      <footer v-if="current" class="picks-footnote">
        <p v-if="current.fingerprint?.selection" class="muted">
          <template v-if="current.fingerprint.selection.strategies?.length">
            选股策略榜（前 {{ current.fingerprint.selection.strategies.length }} 名）：
            <template v-for="(item, index) in current.fingerprint.selection.strategies" :key="item.strategy_id || index">
              <template v-if="index">、</template>{{ index + 1 }}. {{ item.name }}
              <template v-if="item.grade.end">（近一年中位 {{ pct(item.grade.median_return_pct) }}）</template>
            </template>
            <template v-if="current.fingerprint.selection.strategies[0]?.grade.end">
              · 成绩截至 {{ current.fingerprint.selection.strategies[0].grade.end }}
            </template>
          </template>
          <template v-else>
            选股策略：{{ current.fingerprint.selection.name }}
            <template v-if="current.fingerprint.selection.grade.end">
              · 近一年收益中位数 {{ pct(current.fingerprint.selection.grade.median_return_pct) }}
              · 成绩截至 {{ current.fingerprint.selection.grade.end }}
            </template>
            <template v-else> · 暂无可用的稳定性成绩</template>
          </template>
        </p>
        <p v-if="current.target_is_today" class="muted">基于上一交易日收盘数据，不使用今日盘中数据。若已开盘，请勿将清单视为盘中入场信号。</p>
      </footer>
    </section>

    <section class="picks-card">
      <div class="history-head">
        <div>
          <h3>前 5 个推荐日</h3>
          <p class="muted">不包含上方当前清单。按信号交易日排列，展示当时保存的推荐清单。</p>
        </div>
        <button class="btn ghost" :aria-expanded="historyOpen" @click="historyOpen = !historyOpen">
          {{ historyOpen ? '收起表格' : '展开表格' }}
        </button>
      </div>
      <p v-if="historyError" role="alert" class="picks-error">
        历史清单加载失败：{{ historyError }}<template v-if="history">（下方为上次加载的历史）</template>
      </p>
      <p v-else-if="hasLoaded && !history?.days.length" class="muted">暂无历史交易日。</p>
      <div v-if="historyOpen && history?.days.length" ref="historyTable" class="history-table-wrap">
        <table class="history-table">
          <thead>
            <tr>
              <th v-for="day in history.days" :key="day.trade_date">{{ day.trade_date }}</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td v-for="day in history.days" :key="day.trade_date" :data-pick-date="day.trade_date" class="history-date-cell">
                <div class="history-target">
                  目标 {{ day.for_date || '—' }}
                  <span v-if="day.picks.length" class="history-avg">
                    等权推荐至今 {{ pct(dayAverageReturn(day)) }}
                  </span>
                </div>
                <div v-if="day.picks.length" class="history-picks">
                  <div v-for="pick in day.picks" :key="pick.id" class="history-pick">
                    <button class="history-stock" @click="emit('select', { symbol: pick.symbol, name: pick.name, date: day.trade_date })">
                      {{ pick.name }} <span class="muted">{{ pick.symbol }}</span>
                    </button>
                    <div class="history-pick-meta">
                      <span class="muted">{{ historyAction(pick) }}</span>
                      <span class="since-return" :class="pick.since_return_pct == null ? '' : pick.since_return_pct >= 0 ? 'up' : 'down'"
                            :title="`按推荐日收盘价到 ${day.since_as_of || '最新收盘'} 计算`">
                        推荐至今 {{ pct(pick.since_return_pct) }}
                      </span>
                    </div>
                  </div>
                </div>
                <div v-else class="history-empty">{{ day.reason || '未生成' }}</div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-if="historyOpen && !history?.days.length && hasLoaded" class="muted">暂无可展示的推荐明细。</p>
    </section>
  </section>
</template>

<style scoped>
.picks-panel { display: grid; gap: .7rem; padding: .75rem; }
.batch-header, .stock-header { display: flex; flex-wrap: wrap; align-items: center; gap: .35rem .65rem; }
.batch-header { justify-content: space-between; align-items: start; }
.batch-actions { display: flex; flex-wrap: wrap; gap: .4rem; }
.picks-header h2, .picks-card h3 { margin: 0 0 .3rem; }
.picks-header p, .picks-card p { margin: .3rem 0; }
.picks-header p, .muted { color: var(--muted); }
.picks-card, .stock-card { min-width: 0; padding: .8rem; background: var(--panel); border: 1px solid var(--border); border-radius: var(--radius); overflow-wrap: anywhere; }
.target-date { display: inline-block; margin-inline-start: .35rem; color: var(--accent-text); font-variant-numeric: tabular-nums; }
.batch-status { color: var(--text-soft); font-weight: 600; }
.stock-list { display: grid; gap: .45rem; margin-top: .55rem; }
.stock-card { background: var(--panel-2); padding: .7rem .8rem; }
.stock-header h4 { margin: 0; font-size: .98rem; }
.stock-header h4 span { margin-inline-start: .2rem; font-size: .85em; font-weight: normal; }
.mode { border: 1px solid var(--accent-line); border-radius: .4rem; padding: .1rem .4rem; color: var(--accent-text); background: var(--accent-soft); white-space: nowrap; }
.operation { margin: .65rem 0; padding: .35rem .75rem; background: var(--bg-soft); border-inline-start: 2px solid var(--accent); border-radius: .35rem; }
.since-return { font-variant-numeric: tabular-nums; font-weight: 600; white-space: nowrap; }
.since-return.up { color: var(--up, #16a34a); }
.since-return.down { color: var(--down, #dc2626); }
.pick-details { margin: .15rem 0 .25rem; }
.pick-details summary { cursor: pointer; color: var(--accent-text); padding: .2rem 0; }
.strategy-detail { margin-top: .5rem; padding-top: .4rem; border-top: 1px dashed var(--border); }
.strategy-detail h5 { margin: .2rem 0 .35rem; font-size: .92rem; }
.stock-open { margin-inline-start: auto; }
.history-head { display: flex; justify-content: space-between; align-items: flex-start; gap: .8rem; }
.history-head h3 { margin-bottom: .2rem; }
.history-table-wrap { margin-top: .55rem; overflow: auto; border: 1px solid var(--border); border-radius: .45rem; }
.history-table { width: 100%; border-collapse: collapse; font-size: .9em; table-layout: fixed; }
.history-table th, .history-table td { padding: .45rem .6rem; border-bottom: 1px solid var(--border); text-align: left; }
.history-table th { color: var(--muted); font-weight: 600; background: var(--bg-soft); white-space: nowrap; width: 20%; }
.history-table td { vertical-align: top; white-space: normal; }
.history-table tbody tr:last-child td { border-bottom: 0; }
.history-table tbody tr:hover { background: var(--bg-soft); }
.history-date-cell { min-width: 160px; }
.history-target { margin-bottom: .35rem; color: var(--muted); font-size: .85em; }
.history-avg { display: block; margin-top: .15rem; color: var(--text-soft); font-variant-numeric: tabular-nums; }
.history-picks { display: grid; gap: .3rem; }
.history-pick { padding-top: .3rem; border-top: 1px dashed var(--border); }
.history-pick:first-child { padding-top: 0; border-top: 0; }
.history-pick-meta { display: flex; justify-content: space-between; gap: .4rem; margin-top: .15rem; font-size: .85em; }
.history-empty { color: var(--muted); font-size: .85em; }
.history-stock { border: 0; background: none; padding: 0; color: var(--accent-text); font: inherit; cursor: pointer; text-align: left; }
.history-stock .muted { font-size: .9em; }
.evidence { margin: .35rem 0 .65rem; padding-left: 1.3rem; overflow-wrap: anywhere; }
.evidence li + li { margin-top: .35rem; }
.agent-summary { margin: .5rem 0; padding: .4rem .7rem; background: var(--bg-soft); border-inline-start: 2px solid var(--accent); border-radius: .35rem; }
.agent-summary .warn { color: var(--warn-text); }
.agent-intent { display: flex; flex-wrap: wrap; align-items: baseline; gap: .35rem .5rem; margin: .45rem 0; font-size: .95em; }
.intent-badge { display: inline-block; padding: .05rem .45rem; border: 1px solid var(--border); border-radius: .4rem; font-size: .85em; white-space: nowrap; }
.intent-badge.buy { color: var(--accent-text); border-color: var(--accent-line); background: var(--accent-soft); font-weight: 600; }
.intent-badge.watch { color: var(--text-soft); background: var(--bg-soft); }
.intent-badge.abandon { color: var(--warn-text); border-color: var(--warn-text); background: transparent; }
.intent-badge.unknown { color: var(--muted); border-style: dashed; }
.picks-error { color: var(--warn-text); }
.picks-degraded { margin: .5rem 0; padding: .4rem .7rem; border-radius: .35rem;
  background: var(--bg-soft); border-inline-start: 2px solid var(--warn-text); color: var(--text-soft); }
.picks-footnote { margin-top: .9rem; padding-top: .5rem; border-top: 1px solid var(--border); }
.picks-footnote p { margin: .2rem 0; }
</style>
