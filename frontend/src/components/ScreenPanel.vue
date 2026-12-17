<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api } from '../api'
import type {
  PresetItem,
  ScreenField,
  ScreenQueryPayload,
  ScreenResult,
  StockContextPayload,
} from '../types'

const emit = defineEmits<{
  (e: 'select', symbol: string): void
  (e: 'backtest', query: ScreenQueryPayload): void
  (e: 'context', payload: StockContextPayload): void
}>()

const text = ref('')
const loading = ref(false)
const error = ref('')
const result = ref<ScreenResult | null>(null)
const fields = ref<Record<string, ScreenField>>({})
const asOf = ref('')
const symbolCount = ref(0)
const showQuery = ref(false)
const savedNote = ref('')

const PRESETS_FALLBACK: PresetItem[] = [
  { id: 'low-valuation', label: '低估值蓝筹', text: '市盈率低于15、ROE大于15%、市值超过500亿' },
  { id: 'growth', label: '高成长', text: '营收增速大于25%、净利润增速大于25%、市盈率低于60' },
  { id: 'high-dividend', label: '高股息防御', text: '股息率超过4%、市盈率低于20、资产负债率低于60' },
  { id: 'oversold', label: '超跌反弹', text: '股价回撤超过40%、ROE大于8%、换手率大于2' },
  { id: 'price-volume', label: '量价齐升', text: '量比大于1.5、近20日涨幅大于10%、成交额大于5亿' },
  { id: 'volume-breakout', label: '放量突破', text: '近5日涨幅大于8%、量能波动20日大于0.3、成交额大于3亿' },
  { id: 'low-volatility', label: '低波动', text: '量能波动20日小于0.3、市盈率低于30、成交额大于1亿' },
  { id: 'earnings-surprise', label: '业绩预增', text: '净利润增速大于50%、营收增速大于20%、市盈率低于50' },
  { id: 'below-book', label: '破净修复', text: '市净率低于1、ROE大于5、资产负债率低于70' },
  { id: 'main-inflow', label: '主力流入', text: '近20日主力净流入超过3亿、换手率大于2、市盈率低于40' },
  { id: 'post-announcement', label: '公告后强势', text: '公告后漂移大于5、市盈率低于40、成交额大于1亿' },
  { id: 'limit-up-pullback', label: '涨停回踩', text: '近5日涨停、换手率大于5、市盈率低于60' },
]

const presets = ref<PresetItem[]>(PRESETS_FALLBACK)

async function loadPresets() {
  try {
    const data = await api.screenerPresets()
    if (data.presets?.length) presets.value = data.presets
  } catch {
    /* 接口挂了也要能筛股：退回内置预设 */
  }
}
/** 策略库点「用它选股」：按策略的 ScreenQuery DSL 直接跑当前截面。 */
async function applyStrategy(query: ScreenQueryPayload) {
  if (loading.value) return
  loading.value = true
  error.value = ''
  selectedPreset.value = null
  try {
    result.value = await api.screenerRun(query)
    text.value = query.title || ''
    showQuery.value = true
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : String(exc)
    result.value = null
  } finally {
    loading.value = false
  }
}

defineExpose({ loadPresets, applyStrategy })

const visibleFields = computed(() => {
  if (!result.value) return []
  return result.value.columns.filter((name) => name !== 'symbol')
})

function fmt(value: any, field: string): string {
  if (value === null || value === undefined) return '—'
  const spec = fields.value[field]
  if (typeof value !== 'number') return String(value)
  if (!spec) return value.toLocaleString('zh-CN', { maximumFractionDigits: 2 })
  if (spec.kind === 'money') {
    const amount = spec.unit === '万元' ? value * 1e4 : value
    if (Math.abs(amount) >= 1e8) return `${(amount / 1e8).toFixed(2)} 亿`
    if (Math.abs(amount) >= 1e4) return `${(amount / 1e4).toFixed(1)} 万`
    return amount.toFixed(0)
  }
  if (spec.kind === 'ratio') {
    return `${value.toFixed(2)}${spec.unit === '%' ? '%' : ''}`
  }
  if (spec.kind === 'count' || spec.kind === 'rank') return value.toFixed(0)
  return String(value)
}

function label(field: string): string {
  if (field === 'name') return '名称'
  if (field === 'industry') return '行业'
  return fields.value[field]?.label || field
}

const selectedPreset = ref<PresetItem | null>(null)

async function run(preset?: PresetItem) {
  if (loading.value) return
  if (preset) {
    selectedPreset.value = preset
    text.value = preset.text || preset.label
  }
  const query = text.value.trim()
  if (!query) return
  loading.value = true
  error.value = ''
  try {
    result.value = selectedPreset.value?.id
      ? await api.screenerPresetRun(selectedPreset.value.id)
      : await api.screenerAsk(query, 50)
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : String(exc)
    result.value = null
  } finally {
    loading.value = false
  }
}

function sendBacktest() {
  const query = result.value?.query
  if (!query) return
  emit('backtest', query)
}

function openContext(row: Record<string, unknown>, event: MouseEvent) {
  const symbol = typeof row.symbol === 'string' ? row.symbol : ''
  if (!symbol) return
  const name = typeof row.name === 'string' ? row.name : ''
  emit('context', {
    symbol,
    name,
    x: event.clientX,
    y: event.clientY,
  })
}

async function saveCandidate() {
  const query = result.value?.query
  if (!query) return
  const name = window.prompt("策略名称：", query.title || "我的策略")
  if (name === null) return
  const horizon = window.prompt("周期（short / mid / long）：", "mid")
  if (horizon === null) return
  const invalidation = window.prompt(
    "失效条件（必填，什么情况下停用）：",
    "组合连续 4 周跑输沪深300 时停用",
  )
  if (invalidation === null) return
  if (!invalidation.trim()) {
    error.value = "必须写失效条件：没有停用条件的策略等于永远不淘汰"
    return
  }
  try {
    await api.strategyCreate({
      name: name.trim() || query.title || "我的策略",
      query,
      horizon: (horizon || "mid").trim(),
      invalidation: invalidation.trim(),
      notes: result.value?.query?.explanation || "",
    })
    savedNote.value = "已存为候选策略，去「策略研究 → 策略库」查看"
  } catch (exc) {
    error.value = `存为候选失败：${exc instanceof Error ? exc.message : String(exc)}`
  }
}

onMounted(async () => {
  void loadPresets()
  try {
    const [fieldList, meta] = await Promise.all([api.screenerFields(), api.screenerMeta()])
    fields.value = Object.fromEntries(fieldList.fields.map((item) => [item.name, item]))
    asOf.value = meta.as_of
    symbolCount.value = meta.symbols
  } catch {
    /* screener is optional: a panel without the catalogue still renders */
  }
})

const HORIZON_TEXT: Record<string, string> = { short: '短线', mid: '中线', long: '长线' }
const HORIZON_ORDER: Record<string, number> = { short: 0, mid: 1, long: 2 }

function presetTitle(preset: PresetItem): string {
  const parts = [preset.text || ""]
  if (preset.total_return_pct != null) {
    parts.push(`默认起点收益 ${pct(preset.total_return_pct)}`)
  }
  if (preset.stability) {
    const s = preset.stability
    parts.push(`近一年起点中位收益 ${pct(s.median_return_pct)} · 截至 ${s.end}`,
      `最差 ${pct(s.worst_return_pct)} · 最好 ${pct(s.best_return_pct)} · 盈利 ${s.profitable}/${s.phases} 个起点`)
  }
  if (preset.excess_cagr_pct != null) {
    parts.push(`超额 ${preset.excess_cagr_pct.toFixed(2)}%`)
  }
  if (preset.status) parts.push(`状态 ${preset.status}`)
  if (preset.gate_passed === false) parts.push("未过门槛：只作参考")
  return parts.filter(Boolean).join("\n")
}

function horizonText(value?: string): string {
  return HORIZON_TEXT[value || 'long'] || '—'
}

/** 表格里的百分比：null 显示 —，0 位小数用于胜率/仓位。 */
function pct(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined) return '—'
  return `${value >= 0 ? '+' : ''}${value.toFixed(digits)}%`
}
</script>

<template>
  <section class="panel card">
    <div class="research-head">
      <div>
        <h3 style="margin: 0">选股器</h3>
        <div class="sub-meta" style="margin-top: 4px">
          点预设直接筛选，无需模型；手动输入或修改条件使用自然语言解析
          <span v-if="asOf">（数据截至 {{ asOf }}，{{ symbolCount }} 只）</span>
        </div>
      </div>
      <button class="btn" :disabled="loading || !text.trim()" @click="run()">
        {{ loading ? '筛选中…' : '开始筛选' }}
      </button>
    </div>

    <textarea
      v-model="text"
      @input="selectedPreset = null"
      class="screen-input"
      rows="2"
      placeholder="例如：市盈率低于30、ROE大于15%、近20日主力净流入为正、近5日没有涨停"
      @keydown.ctrl.enter="run()"
    ></textarea>

    <div class="screen-presets">
      <button
        v-for="(preset, index) in presets"
        :key="preset.id"
        class="chip"
        :disabled="loading"
        :title="presetTitle(preset)"
        @click="run(preset)"
      >
        <span
          v-if="index < 10 && preset.median_return_pct != null && preset.status !== 'fallback'"
          class="preset-rank-badge"
          :title="`近一年起点中位收益排名第 ${index + 1} 名`"
        >TOP {{ index + 1 }}</span>
        {{ preset.label }}
        <span v-if="preset.median_return_pct != null" class="preset-return">
          中位 {{ pct(preset.median_return_pct, 1) }}
        </span>
        <span v-if="preset.gate_passed === false" class="preset-warn" title="未过门槛">⚠</span>
      </button>
    </div>


    <div v-if="error" class="error-bar" style="margin-top: 10px">{{ error }}</div>

    <div v-if="result" style="margin-top: 12px">
      <div class="screen-result-head">
        <div class="sub-meta" style="margin: 0">
          {{ result.query?.title || '筛选结果' }}——{{ result.query?.explanation }}
          ｜命中 <strong>{{ result.total_matched }}</strong> 只，展示 {{ result.returned }} 只
        </div>
        <div style="display: flex; gap: 8px; align-items: center">
          <button class="btn ghost" :disabled="!result.query" @click="sendBacktest">
            用这些条件回测
          </button>
          <button class="btn ghost" :disabled="!result.query" @click="saveCandidate">
            存为候选策略
          </button>
        </div>
      </div>

      <div v-if="result.executable === false" class="error-bar" style="margin-top: 8px">
        研究闸门：{{ result.gate_reason || '只研究，不可执行' }}。这份结果仅供研究，不能作为买入依据。
      </div>

      <div class="screen-table-wrap">
        <table class="screen-table">
          <thead>
            <tr>
              <th>代码</th>
              <th v-for="field in visibleFields" :key="field">{{ label(field) }}</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="row in result.rows"
              :key="row.symbol"
              class="screen-row"
              @click="emit('select', row.symbol)"
              @contextmenu.prevent="openContext(row, $event)"
            >
              <td class="mono">{{ row.symbol }}</td>
              <td v-for="field in visibleFields" :key="field">{{ fmt(row[field], field) }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <details class="screen-query" :open="showQuery" @toggle="showQuery = !showQuery">
        <summary>查看查询条件</summary>
        <pre>{{ JSON.stringify(result.query, null, 2) }}</pre>
      </details>
    </div>

    <div v-else-if="!loading" class="loading" style="margin-top: 12px">
      输入条件或点一个预设，结果里的任意一行可以直接点开做研究。
    </div>
  </section>
</template>
