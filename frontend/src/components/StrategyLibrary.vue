<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api } from '../api'
import type { StrategyRow, StrategyStatus } from '../types'

/**
 * 策略库：策略是实体，有状态、有成绩、有留档。
 *
 * 状态机刻意做窄（后端校验）：candidate → watch → champion 是可升级路径，
 * 反向可降级，任何状态可淘汰（要写理由），淘汰后可恢复为观察。
 * 每周排名只决定表格里的顺序，不自动改状态——改状态必须点按钮并留理由。
 */
const emit = defineEmits<{ (e: 'backtest', row: StrategyRow): void; (e: 'grades-updated'): void }>()

const rows = ref<StrategyRow[]>([])
const loading = ref(false)
const error = ref('')
const note = ref('')
const busy = ref('')
const retireEnabled = ref(true)          // 淘汰默认关闭，由后端 retire_enabled 决定
const fullBusy = ref(false)
const fullNote = ref('')
const group = ref<'all' | 'short' | 'mid' | 'long'>('all')
const expandedId = ref<string | null>(null)
const fieldLabels = ref<Record<string, string>>({})

function toggleDetails(id: string) {
  expandedId.value = expandedId.value === id ? null : id
}

function selectionOrder(row: StrategyRow) {
  const sort = row.query.sort || []
  const parts = sort.map(s => `${fieldLabels.value[s.field] || s.field}${s.desc === false ? '升序' : '降序'}`)
  if (!sort.some(s => s.field === 'total_mv')) parts.push('总市值降序')
  return [...parts, '股票代码升序'].join(' → ')
}

const HORIZON_TEXT: Record<string, string> = { short: '短线', mid: '中线', long: '长线' }
const SOURCE_TEXT = new Map([
  ['hand', '人工编写'],
  ['manual', '手动创建'],
  ['ai_composed', 'AI 组合'],
  ['ai_fused', 'AI 融合'],
  ['factor_combo', '因子组合'],
  ['neighbourhood', '参数变体'],
  ['profile', '市场画像'],
])

function sourceCode(row: StrategyRow) {
  return row.source?.trim() || row.provenance?.origin?.trim() || ''
}

function sourceText(row: StrategyRow) {
  const code = sourceCode(row)
  return SOURCE_TEXT.get(code) ?? (code || '未记录')
}

const HORIZON_TABS: Array<{ key: 'all' | 'short' | 'mid' | 'long'; label: string }> = [
  { key: 'all', label: '全部' },
  { key: 'short', label: '短线' },
  { key: 'mid', label: '中线' },
  { key: 'long', label: '长线' },
]

const returnColumns = [
  { key: 'year1', label: '近一年收益中位数' },
  { key: 'year2', label: '近二年收益中位数' },
] as const
type ReturnWindow = (typeof returnColumns)[number]['key']
const sortWindow = ref<ReturnWindow>('year1')
const descending = ref(true)

function sortBy(key: ReturnWindow) {
  descending.value = key !== sortWindow.value || !descending.value
  sortWindow.value = key
}

function medianReturn(row: StrategyRow) {
  return sortWindow.value === 'year1' ? row.stability?.median_return_pct : row.stability?.year2?.median_return_pct
}

const visible = computed(() => {
  const selected = rows.value.filter(row => group.value === 'all' || (row.horizon || 'long') === group.value)
  return selected.sort((a, b) => {
    const x = medianReturn(a), y = medianReturn(b)
    if (x == null || y == null) return Number(x == null) - Number(y == null)
    return descending.value ? y - x : x - y
  })
})

const STATUS_TEXT: Record<StrategyStatus, string> = {
  template: '模板',
  champion: '正式',
  watch: '观察',
  candidate: '候选',
  retired: '淘汰',
  paused: '暂停',
}

const counts = computed(() => {
  const map: Record<string, number> = {}
  for (const row of rows.value) map[row.status] = (map[row.status] ?? 0) + 1
  return map
})

async function load() {
  loading.value = true
  error.value = ''
  try {
    const data = await api.strategies()
    rows.value = data.strategies
    retireEnabled.value = data.retire_enabled !== false
  } catch (exc) {
    error.value = `策略库加载失败：${exc instanceof Error ? exc.message : String(exc)}`
  } finally {
    loading.value = false
  }
}

async function runFullBacktest() {
  if (fullBusy.value) return
  fullBusy.value = true
  fullNote.value = '全量回测已启动：周度批次、近一年及近二年全部调仓起点、预设 TOP 10…'
  try {
    const started = await api.strategyFullBacktest(10)
    const jobId = started.job_id
    // 轮询：任务在后台线程跑，页面刷新也不影响（但会丢 job 视图）
    for (let attempt = 0; attempt < 240; attempt += 1) {
      await new Promise((resolve) => setTimeout(resolve, 5000))
      const job = await api.strategyJob(jobId)
      if (job.status === 'failed') {
        fullNote.value = `全量回测失败：${job.error || '未知错误'}`
        break
      }
      if (job.status === 'done' && job.result) {
        const result = job.result
        const failed = result.failed?.length ? `，失败 ${result.failed.length} 条` : ''
        fullNote.value =
          `完成：批次 #${result.batch_id ?? '?'}，回测 ${result.rows} 条` +
          `，稳定性成绩 ${result.graded} 条，刷新预设 ${result.refreshed} 条${failed}`
        await load()
        emit('grades-updated')
        break
      }
      fullNote.value = `全量回测中…（已等待 ${(attempt + 1) * 5} 秒）`
    }
  } catch (exc) {
    fullNote.value = `全量回测失败：${exc instanceof Error ? exc.message : String(exc)}`
  } finally {
    fullBusy.value = false
  }
}

function canUpgrade(row: StrategyRow): boolean {
  return (
    row.status === 'template' ||
    row.status === 'candidate' ||
    row.status === 'watch' ||
    row.status === 'retired'
  )
}

function canDowngrade(row: StrategyRow): boolean {
  return row.status === 'champion' || row.status === 'watch'
}

function canRetire(row: StrategyRow): boolean {
  return row.status !== 'retired'
}

async function move(row: StrategyRow, target: StrategyStatus, askReason = false) {
  let reason = ''
  if (askReason || target === 'retired') {
    reason = window.prompt(`把「${row.name}」改为 ${STATUS_TEXT[target]}，理由（会留档）：`, '') ?? ''
    if (reason === null) return
  }
  busy.value = row.id
  note.value = ''
  try {
    await api.strategyStatus(row.id, target, reason)
    note.value = `${row.name} → ${STATUS_TEXT[target]}`
    await load()
  } catch (exc) {
    note.value = `操作失败：${exc instanceof Error ? exc.message : String(exc)}`
  } finally {
    busy.value = ''
  }
}

async function upgrade(row: StrategyRow) {
  const target: StrategyStatus =
    row.status === 'template' ? 'candidate' : row.status === 'candidate' ? 'watch' : 'champion'
  await move(row, target, true)
}

async function downgrade(row: StrategyRow) {
  const target: StrategyStatus = row.status === 'champion' ? 'watch' : 'candidate'
  await move(row, target, true)
}

async function clone(row: StrategyRow) {
  busy.value = row.id
  note.value = ''
  try {
    const copy = await api.strategyClone(row.id)
    note.value = `已克隆为 ${copy.id}`
    await load()
  } catch (exc) {
    note.value = `克隆失败：${exc instanceof Error ? exc.message : String(exc)}`
  } finally {
    busy.value = ''
  }
}

async function rerun(row: StrategyRow) {
  busy.value = row.id
  note.value = `正在重跑「${row.name}」（近一年）…`
  try {
    const result = await api.strategyRun(row.id)
    note.value = `已重跑：超额年化 ${fmt(result.metrics.excess_cagr_pct)}`
    await load()
  } catch (exc) {
    note.value = `重跑失败：${exc instanceof Error ? exc.message : String(exc)}`
  } finally {
    busy.value = ''
  }
}

function fmt(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined) return '—'
  return `${value >= 0 ? '+' : ''}${value.toFixed(digits)}%`
}

function tone(value: number | null | undefined): string {
  if (value === null || value === undefined) return 'muted'
  return value >= 0 ? 'up' : 'down'
}

onMounted(load)
onMounted(async () => {
  try {
    const { fields } = await api.screenerFields()
    fieldLabels.value = Object.fromEntries(fields.map(f => [f.name, f.label]))
  } catch { /* 没有字段字典时仍按原字段名展示条件。 */ }
})
</script>

<template>
  <section class="panel card">
    <div class="research-head">
      <div>
        <h3 style="margin: 0">策略库</h3>
        <div class="sub-meta" style="margin-top: 4px">
          正式 {{ counts.champion ?? 0 }} · 观察 {{ counts.watch ?? 0 }} ·
          候选 {{ counts.candidate ?? 0 }} · 淘汰 {{ counts.retired ?? 0 }}
          <span v-if="loading">｜加载中…</span>
        </div>
      </div>
      <div style="display: flex; gap: 8px; align-items: center">
        <span v-if="note" class="sub-meta">{{ note }}</span>
        <button type="button" class="btn ghost" :disabled="loading" @click="load">刷新</button>
        <button type="button" class="btn" :disabled="fullBusy || loading" @click="runFullBacktest">
          {{ fullBusy ? '全量回测中…' : '全量回测' }}
        </button>
      </div>
    </div>

    <div v-if="error" class="error-bar" style="margin-top: 10px">{{ error }}</div>
    <div v-if="fullNote" class="sub-meta" style="margin-top: 8px">{{ fullNote }}</div>

    <div class="strategy-tabs" style="margin-top: 10px">
      <button
        v-for="item in HORIZON_TABS"
        :key="item.key"
        type="button"
        class="strategy-tab"
        :class="{ active: group === item.key }"
        @click="group = item.key"
      >
        {{ item.label }}
      </button>
      <span class="sub-meta" style="margin-left: 8px">
        短线：3 日调仓 / 5 只｜中线：10 日调仓 / 8 只｜长线：20 日调仓 / 10 只——周期不同，参数与门槛都不同
      </span>
    </div>

    <div class="screen-table-wrap strategy-list-window">
      <table class="screen-table">
        <thead>
          <tr>
            <th>策略</th>
            <th scope="col">来源</th>
            <th>稳定收益指标（近一年）</th>
            <th v-for="col in returnColumns" :key="col.key"
                :aria-sort="sortWindow === col.key ? (descending ? 'descending' : 'ascending') : undefined">
              <button type="button" class="sort-heading" @click="sortBy(col.key)">
                {{ col.label }} <span aria-hidden="true">{{ sortWindow !== col.key ? '↕' : descending ? '↓' : '↑' }}</span>
              </button>
            </th>
            <th>最后复核</th>
            <th style="min-width: 230px">操作</th>
          </tr>
        </thead>
        <tbody>
          <template v-for="row in visible" :key="row.id">
          <tr class="strategy-summary" :class="{ expanded: expandedId === row.id }" @click="toggleDetails(row.id)">
            <td class="strategy-identity">
              <button type="button" class="detail-toggle" :aria-expanded="expandedId === row.id"
                :aria-controls="expandedId === row.id ? `detail-${row.id}` : undefined" @click.stop="toggleDetails(row.id)">
                <span aria-hidden="true">{{ expandedId === row.id ? '▾' : '▸' }}</span> {{ row.name }}
              </button>
              <div>
                <span class="strategy-status" :class="`status-${row.status}`">{{ STATUS_TEXT[row.status] }}</span>
                <span class="strategy-horizon">{{ HORIZON_TEXT[row.horizon || 'long'] }}</span>
              </div>
            </td>
            <td :title="sourceCode(row) || undefined">{{ sourceText(row) }}</td>
            <td class="phase-results">
              <template v-if="row.stability">
                <div>最差 {{ fmt(row.stability.worst_return_pct, 2) }}</div>
                <div>最好 {{ fmt(row.stability.best_return_pct, 2) }}</div>
              </template>
              <span v-else class="sub-meta">待验证：暂无多起点回测成绩</span>
            </td>
            <td class="mono">
              <strong :class="tone(row.stability?.median_return_pct)">{{ fmt(row.stability?.median_return_pct, 2) }}</strong>
              <div class="sub-meta">超额年化 {{ fmt(row.stability?.median_excess_cagr_pct, 2) }}</div>
            </td>
            <td class="mono">
              <strong :class="tone(row.stability?.year2?.median_return_pct)">{{ fmt(row.stability?.year2?.median_return_pct, 2) }}</strong>
              <div class="sub-meta">超额年化 {{ fmt(row.stability?.year2?.median_excess_cagr_pct, 2) }}</div>
            </td>
            <td class="mono" style="font-size: 11px">{{ (row.last_checked || '').slice(0, 16) || '—' }}</td>
            <td @click.stop>
              <button
                type="button"
                class="chip"
                :disabled="busy === row.id || !canUpgrade(row)"
                @click="upgrade(row)"
              >
                升级
              </button>
              <button
                type="button"
                class="chip"
                :disabled="busy === row.id || !canDowngrade(row)"
                @click="downgrade(row)"
              >
                降级
              </button>
              <button
                type="button"
                class="chip"
                :disabled="busy === row.id || !canRetire(row) || !retireEnabled"
                :title="retireEnabled ? '淘汰策略' : '淘汰功能未启用'"
                @click="move(row, 'retired')"
              >
                淘汰
              </button>
              <button type="button" class="chip" :disabled="busy === row.id" @click="clone(row)">
                克隆
              </button>
              <button type="button" class="chip" :disabled="busy === row.id" @click="emit('backtest', row)">
                用它回测
              </button>
              <button type="button" class="chip" :disabled="busy === row.id" @click="rerun(row)">
                重跑
              </button>
            </td>
          </tr>
          <tr v-if="expandedId === row.id" :id="`detail-${row.id}`" class="strategy-detail">
            <td colspan="7">
              <dl>
                <dt>策略标识</dt><dd>{{ row.id }}</dd>
                <template v-if="row.notes || row.provenance?.rationale || row.query.explanation">
                  <dt>策略思路</dt><dd>{{ row.notes || row.provenance?.rationale || row.query.explanation }}</dd>
                </template>
                <dt>选股条件</dt>
                <dd>
                  <template v-if="row.query.filters?.length">
                    <span v-for="(f, i) in row.query.filters" :key="i" class="filter-clause">{{ fieldLabels[f.field] || f.field }}
                      {{ f.op === 'between' ? '介于' : f.op === 'in' ? '属于' : f.op }}
                      {{ Array.isArray(f.value) ? f.value.join(f.op === 'between' ? ' 至 ' : '、') : f.value }}</span>
                  </template>
                  <template v-else>无额外筛选条件</template>
                </dd>
                <dt>候选排序</dt><dd>{{ selectionOrder(row) }}</dd>
                <dt>回测参数</dt><dd>每 {{ row.params?.rebalance || ({ short: 3, mid: 10, long: 20 }[row.horizon || 'long']) }} 个交易日调仓，最多持有 {{ row.params?.top_n || ({ short: 5, mid: 8, long: 10 }[row.horizon || 'long']) }} 只</dd>
                <dt>起点验证</dt><dd v-if="row.stability">{{ row.stability.start }} 至 {{ row.stability.end }} · 盈利起点 {{ row.stability.profitable }}/{{ row.stability.phases }} · 风险预算 {{ row.stability.budget_mode }}</dd>
                <dd v-else>暂无多起点回测成绩</dd>
                <template v-if="row.invalidation"><dt>失效条件</dt><dd>{{ row.invalidation }}</dd></template>
              </dl>
            </td>
          </tr>
          </template>
          <tr v-if="!rows.length && !loading">
            <td colspan="7" class="loading">策略库为空</td>
          </tr>
        </tbody>
      </table>
    </div>

    <div class="stability-guide">
      <span>点击近一年或近二年收益表头可切换升降序，不改变策略状态。收益和超额年化均取各调仓起点的中位数，超额以沪深300为基准。</span>
    </div>
  </section>
</template>

<style scoped>
.strategy-list-window { margin-top: 8px; max-height: 720px; }
.strategy-summary, .detail-toggle { cursor: pointer; }
.strategy-summary:hover, .strategy-summary.expanded { background: var(--accent-soft); }
.detail-toggle { border: 0; background: transparent; padding: 0; color: inherit; font: inherit; text-align: left; }
.strategy-detail td { white-space: normal; background: var(--panel-2); }
.strategy-detail dl { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 5px 12px; margin: 5px; max-width: 70ch; text-align: left; }
.strategy-detail dt { color: var(--muted); }
.strategy-detail dd { margin: 0; overflow-wrap: anywhere; }
.filter-clause { display: inline-block; margin-right: 8px; }
.sort-heading { padding: 0; border: 0; background: transparent; color: inherit; font: inherit; cursor: pointer; }
.sort-heading:hover, .sort-heading:focus-visible { color: var(--accent); }
.stability-guide { margin-top: 10px; padding: 8px 12px; border-left: 3px solid var(--accent); background: var(--panel-2); }
.stability-guide span { font-size: 12px; color: var(--text-soft); }
.strategy-identity { width: 9rem; min-width: 7rem; max-width: 10rem; white-space: normal; overflow-wrap: anywhere; }
.phase-results { line-height: 1.55; font-variant-numeric: tabular-nums; }
</style>
