<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { api } from '../api'
import type { QuickDiagnosis, QuickReviewStats } from '../types'

const props = defineProps<{ symbol: string | null }>()

const data = ref<QuickDiagnosis | null>(null)
const loading = ref(false)
const error = ref('')
const horizon = ref<'t5' | 't20'>('t5')
const review = ref<QuickReviewStats | null>(null)
const reviewLoading = ref(false)
const history = ref<any[]>([])
let token = 0

const block = computed(() => (data.value ? data.value.scenarios[horizon.value] : null))

function messageOf(exc: unknown) {
  return exc instanceof Error ? exc.message : String(exc)
}

function num(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—'
  return value.toFixed(digits)
}

function pct(value: number | null | undefined, sign = true): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—'
  const prefix = sign && value > 0 ? '+' : ''
  return `${prefix}${value.toFixed(2)}%`
}

function price(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—'
  return value.toLocaleString('zh-CN', { maximumFractionDigits: 2 })
}

function tone(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value) || value === 0) return 'flat'
  return value > 0 ? 'up' : 'down'
}

async function load() {
  if (!props.symbol) {
    data.value = null
    return
  }
  const current = ++token
  loading.value = true
  error.value = ''
  data.value = null
  try {
    const result = await api.quickDiagnose(props.symbol)
    if (current === token) {
      data.value = result
      void loadHistory()
    }
  } catch (exc) {
    if (current === token) {
      data.value = null
      const message = messageOf(exc)
      error.value =
        message.includes('404') || message.includes('Not Found')
          ? '接口不存在（404）：后端可能还没重启，尚未加载 /api/quick 路由。'
          : `技术快诊失败：${message}`
    }
  } finally {
    if (current === token) loading.value = false
  }
}

async function loadReview() {
  try {
    review.value = await api.quickReviewStats()
  } catch {
    review.value = null
  }
}

async function loadHistory() {
  if (!props.symbol) {
    history.value = []
    return
  }
  try {
    const result = await api.quickHistory(props.symbol)
    history.value = result.rows
  } catch {
    history.value = []
  }
}

async function runReview() {
  if (reviewLoading.value) return
  reviewLoading.value = true
  try {
    review.value = await api.quickReview()
    await loadHistory()
  } catch (exc) {
    error.value = `预测打分失败：${messageOf(exc)}`
  } finally {
    reviewLoading.value = false
  }
}

watch(
  () => props.symbol,
  () => {
    horizon.value = 't5'
    history.value = []
    void load()
  },
  { immediate: true },
)

onMounted(() => {
  void loadReview()
})
</script>

<template>
  <section class="panel card quick-panel">
    <div class="research-head">
      <div>
        <h3 style="margin: 0">技术快诊</h3>
        <div class="sub-meta" style="margin-top: 4px">
          规则引擎 · 秒级 · 不调模型；阶段 / 关键位 / T+5、T+20 情景概率
        </div>
      </div>
      <button class="btn" :disabled="loading || !symbol" @click="load">
        {{ loading ? '计算中…' : '重新快诊' }}
      </button>
    </div>

    <div v-if="error" class="error-bar" style="margin-top: 10px">
      {{ error }}
      <button class="btn ghost" style="margin-left: 8px" @click="load">重试</button>
    </div>

    <div v-if="!symbol" class="loading" style="margin-top: 12px">
      先在自选、大盘或选股里打开一只标的。
    </div>
    <div v-else-if="loading && !data" class="loading" style="margin-top: 12px">
      正在读取本地面板并计算技术阶段…
    </div>

    <template v-if="data">
      <div class="quick-hero">
        <div class="quick-hero-main">
          <div class="quick-title">
            <strong>{{ data.name }}</strong>
            <span class="mono">{{ data.symbol }}</span>
            <span class="badge">{{ data.as_of }}</span>
            <span class="badge">{{ data.engine_version }}</span>
          </div>
          <div class="quick-price" :class="tone(data.pct_chg)">
            {{ price(data.close) }}
            <span>{{ pct(data.pct_chg) }}</span>
          </div>
          <div class="quick-stage-line">
            <span class="quick-stage-badge" :class="tone(data.stage.bias)">
              {{ data.stage.label }}
            </span>
            <span class="sub-meta" style="margin: 0">置信 {{ data.stage.confidence }}/100</span>
            <span class="sub-meta" style="margin: 0">方向分 {{ num(data.direction_score, 1) }}</span>
          </div>
          <p class="quick-one-liner">{{ data.one_liner }}</p>
        </div>
        <div class="quick-hero-side">
          <div class="quick-side-label">技术阶段依据</div>
          <ul class="quick-evidence">
            <li v-for="item in data.stage.evidence" :key="item">{{ item }}</li>
          </ul>
        </div>
      </div>

      <div class="quick-grid">
        <section class="quick-card">
          <div class="quick-card-head">
            <h4>关键位地图</h4>
            <span class="sub-meta" style="margin: 0">ATR {{ num(data.levels.atr) }}</span>
          </div>
          <div class="quick-level-group">
            <div class="quick-level-title down">压力</div>
            <div v-for="item in data.levels.resistances" :key="`r-${item.label}`" class="quick-level">
              <span>{{ item.label }}</span>
              <strong>{{ price(item.price) }}</strong>
              <span :class="tone(item.distance_pct)">{{ pct(item.distance_pct) }}</span>
              <span class="quick-level-tag">{{ item.strength }}</span>
            </div>
            <div v-if="!data.levels.resistances.length" class="quick-empty">上方无近端压力数据</div>
          </div>
          <div class="quick-level-group">
            <div class="quick-level-title up">支撑</div>
            <div v-for="item in data.levels.supports" :key="`s-${item.label}`" class="quick-level">
              <span>{{ item.label }}</span>
              <strong>{{ price(item.price) }}</strong>
              <span :class="tone(item.distance_pct)">{{ pct(item.distance_pct) }}</span>
              <span class="quick-level-tag">{{ item.strength }}</span>
            </div>
            <div v-if="!data.levels.supports.length" class="quick-empty">下方无近端支撑数据</div>
          </div>
        </section>

        <section class="quick-card">
          <div class="quick-card-head">
            <h4>多周期共振</h4>
            <span class="quick-stage-badge" :class="data.resonance_score > 0 ? 'up' : data.resonance_score < 0 ? 'down' : 'flat'">
              {{ data.resonance }}
            </span>
          </div>
          <div v-for="frame in data.timeframes" :key="frame.label" class="quick-frame">
            <span>{{ frame.label }}</span>
            <strong :class="frame.trend === '上行' ? 'up' : frame.trend === '下行' ? 'down' : 'flat'">
              {{ frame.trend }}
            </strong>
            <span class="sub-meta" style="margin: 0">MA20 {{ price(frame.ma20) }}</span>
            <span class="sub-meta" style="margin: 0">{{ pct(frame.slope_pct) }}</span>
          </div>
        </section>

        <section class="quick-card">
          <div class="quick-card-head">
            <h4>相对强弱</h4>
            <span class="sub-meta" style="margin: 0">{{ data.relative_strength.label }}</span>
          </div>
          <div class="quick-kv">
            <span>个股 20 日</span>
            <strong :class="tone(data.relative_strength.stock_ret20)">
              {{ pct(data.relative_strength.stock_ret20) }}
            </strong>
          </div>
          <div class="quick-kv">
            <span>沪深300 20 日</span>
            <strong :class="tone(data.relative_strength.index_ret20)">
              {{ pct(data.relative_strength.index_ret20) }}
            </strong>
          </div>
          <div class="quick-kv">
            <span>20 日超额</span>
            <strong :class="tone(data.relative_strength.excess_20d)">
              {{ pct(data.relative_strength.excess_20d) }}
            </strong>
          </div>
          <div class="quick-kv">
            <span>行业（{{ data.relative_strength.industry || '—' }}）</span>
            <strong :class="tone(data.relative_strength.industry_excess_20d)">
              {{ pct(data.relative_strength.industry_excess_20d) }}
            </strong>
          </div>
        </section>
      </div>

      <section class="quick-scenarios">
        <div class="quick-card-head">
          <h4>方向情景（推算，不是承诺）</h4>
          <div class="quick-tabs">
            <button
              type="button"
              class="chip"
              :class="{ active: horizon === 't5' }"
              @click="horizon = 't5'"
            >
              T+5
            </button>
            <button
              type="button"
              class="chip"
              :class="{ active: horizon === 't20' }"
              @click="horizon = 't20'"
            >
              T+20
            </button>
          </div>
        </div>

        <template v-if="block">
          <div class="quick-prob-bar">
            <span class="up" :style="{ width: `${block.probabilities.up}%` }"></span>
            <span class="flat" :style="{ width: `${block.probabilities.flat}%` }"></span>
            <span class="down" :style="{ width: `${block.probabilities.down}%` }"></span>
          </div>
          <div class="quick-prob-legend">
            <span class="up">上行 {{ block.probabilities.up }}%</span>
            <span class="flat">震荡 {{ block.probabilities.flat }}%</span>
            <span class="down">下行 {{ block.probabilities.down }}%</span>
          </div>
          <div class="quick-scenario-list">
            <div
              v-for="(item, key) in block.scenarios"
              :key="key"
              class="quick-scenario"
              :class="key"
            >
              <div class="quick-scenario-head">
                <strong>{{ item.label }}</strong>
                <span>{{ item.probability }}%</span>
              </div>
              <div class="quick-scenario-row"><span>触发</span>{{ item.trigger }}</div>
              <div class="quick-scenario-row"><span>目标</span>{{ item.target }}</div>
              <div class="quick-scenario-row"><span>失效</span>{{ item.invalidation }}</div>
            </div>
          </div>
          <div class="sub-meta" style="margin-top: 8px">{{ block.definition }}</div>
        </template>
      </section>

      <div class="quick-grid quick-grid-bottom">
        <section class="quick-card">
          <div class="quick-card-head"><h4>观察信号</h4></div>
          <div v-for="item in data.signals" :key="item.text" class="quick-signal">
            <span class="quick-dot" :class="item.direction"></span>
            <span>{{ item.text }}</span>
          </div>
          <div v-if="!data.signals.length" class="quick-empty">暂无可观察信号</div>
        </section>

        <section class="quick-card">
          <div class="quick-card-head"><h4>量价异动</h4></div>
          <div v-for="item in data.anomalies" :key="item.label" class="quick-signal">
            <span class="quick-dot" :class="item.severity === 'high' ? 'down' : 'flat'"></span>
            <span><strong>{{ item.label }}</strong> · {{ item.detail }}</span>
          </div>
          <div v-if="!data.anomalies.length" class="quick-empty">未发现明显异动</div>
        </section>
      </div>

      <div v-if="data.data_gaps.length" class="warning-bar quick-gaps">
        <strong>数据缺口</strong>
        <ul>
          <li v-for="gap in data.data_gaps" :key="gap">{{ gap }}</li>
        </ul>
      </div>

      <div class="quick-footer">
        <div class="sub-meta" style="margin: 0">
          预测已落库，T+5 / T+20 自动打分。
          <template v-if="review">
            已判定 {{ review.reviewed }} / {{ review.total }} 条，命中率
            {{ review.accuracy === null ? '—' : `${review.accuracy}%` }}，Brier
            {{ review.brier === null ? '—' : review.brier }}。
          </template>
          <template v-else>还没有预测账本数据。</template>
        </div>
        <button class="btn ghost" :disabled="reviewLoading" @click="runReview">
          {{ reviewLoading ? '打分中…' : '立即打分' }}
        </button>
      </div>

      <details v-if="history.length" class="quick-history">
        <summary>历史预测（{{ history.length }}）</summary>
        <div class="quick-history-row head">
          <span>数据日</span>
          <span>周期</span>
          <span>阶段</span>
          <span>上/震/下</span>
          <span>结果</span>
        </div>
        <div v-for="row in history" :key="row.id" class="quick-history-row">
          <span>{{ row.as_of }}</span>
          <span>{{ row.horizon }}</span>
          <span>{{ row.stage_label }}</span>
          <span>{{ row.prob_up }} / {{ row.prob_flat }} / {{ row.prob_down }}</span>
          <span :class="row.outcome === 'up' ? 'up' : row.outcome === 'down' ? 'down' : 'flat'">
            {{ row.outcome || '待验证' }}
            <template v-if="row.ret_pct !== null && row.ret_pct !== undefined">
              （{{ pct(row.ret_pct) }}）
            </template>
          </span>
        </div>
      </details>
    </template>
  </section>
</template>

<style scoped>
.quick-hero {
  display: grid;
  grid-template-columns: minmax(0, 1.2fr) minmax(240px, 0.8fr);
  gap: 14px;
  margin-top: 14px;
  padding: 14px;
  border: 1px solid var(--border-soft);
  border-radius: 12px;
  background: var(--bg-soft);
}
.quick-title {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.quick-title strong { font-size: 18px; }
.quick-price {
  margin-top: 6px;
  font-size: 28px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}
.quick-price span { margin-left: 8px; font-size: 14px; font-weight: 500; }
.quick-stage-line {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 8px;
}
.quick-stage-badge {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: 999px;
  border: 1px solid var(--border);
  font-size: 12px;
  font-weight: 600;
}
.quick-stage-badge.up { color: var(--up, #16a34a); border-color: currentColor; background: rgba(22, 163, 74, 0.08); }
.quick-stage-badge.down { color: var(--down, #dc2626); border-color: currentColor; background: rgba(220, 38, 38, 0.08); }
.quick-stage-badge.flat { color: var(--muted); }
.quick-one-liner { margin: 8px 0 0; line-height: 1.6; }
.quick-side-label { color: var(--muted); font-size: 12px; margin-bottom: 4px; }
.quick-evidence { margin: 0; padding-left: 16px; line-height: 1.6; font-size: 12px; color: var(--muted); }
.quick-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
  margin-top: 12px;
}
.quick-grid-bottom { grid-template-columns: repeat(2, minmax(0, 1fr)); }
.quick-card {
  border: 1px solid var(--border-soft);
  border-radius: 10px;
  padding: 12px;
  background: var(--bg-soft);
  min-width: 0;
}
.quick-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
}
.quick-card-head h4 { margin: 0; font-size: 13px; }
.quick-level-group { margin-bottom: 8px; }
.quick-level-title { font-size: 11px; margin-bottom: 2px; }
.quick-level {
  display: grid;
  grid-template-columns: 1fr auto auto auto;
  gap: 6px;
  align-items: baseline;
  padding: 3px 0;
  border-bottom: 1px dashed var(--border-soft);
  font-size: 12px;
}
.quick-level:last-child { border-bottom: 0; }
.quick-level strong { font-variant-numeric: tabular-nums; }
.quick-level-tag { color: var(--muted); font-size: 10px; }
.quick-frame {
  display: grid;
  grid-template-columns: 42px 1fr auto auto;
  gap: 8px;
  align-items: baseline;
  padding: 4px 0;
  border-bottom: 1px dashed var(--border-soft);
  font-size: 12px;
}
.quick-frame:last-child { border-bottom: 0; }
.quick-kv {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  padding: 4px 0;
  border-bottom: 1px dashed var(--border-soft);
  font-size: 12px;
}
.quick-kv:last-child { border-bottom: 0; }
.quick-scenarios {
  margin-top: 12px;
  padding: 12px;
  border: 1px solid var(--border-soft);
  border-radius: 10px;
  background: var(--bg-soft);
}
.quick-tabs { display: flex; gap: 6px; }
.quick-tabs .chip.active { border-color: var(--accent); color: var(--accent-text); background: var(--accent-soft); }
.quick-prob-bar {
  display: flex;
  height: 10px;
  overflow: hidden;
  border-radius: 999px;
  background: var(--border-soft);
}
.quick-prob-bar .up { background: var(--up, #16a34a); }
.quick-prob-bar .flat { background: var(--muted); }
.quick-prob-bar .down { background: var(--down, #dc2626); }
.quick-prob-legend {
  display: flex;
  gap: 14px;
  margin-top: 5px;
  font-size: 11px;
}
.quick-prob-legend .up, .quick-scenario.up strong { color: var(--up, #16a34a); }
.quick-prob-legend .down, .quick-scenario.down strong { color: var(--down, #dc2626); }
.quick-prob-legend .flat { color: var(--muted); }
.quick-scenario-list {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
  margin-top: 10px;
}
.quick-scenario {
  border: 1px solid var(--border-soft);
  border-radius: 8px;
  padding: 8px;
  background: var(--bg);
}
.quick-scenario-head { display: flex; justify-content: space-between; gap: 8px; margin-bottom: 4px; }
.quick-scenario-row { display: flex; gap: 6px; font-size: 11px; line-height: 1.5; }
.quick-scenario-row span { color: var(--muted); min-width: 28px; }
.quick-signal {
  display: flex;
  gap: 8px;
  align-items: baseline;
  padding: 4px 0;
  border-bottom: 1px dashed var(--border-soft);
  font-size: 12px;
  line-height: 1.5;
}
.quick-signal:last-child { border-bottom: 0; }
.quick-dot { width: 7px; height: 7px; border-radius: 50%; flex: 0 0 7px; background: var(--muted); }
.quick-dot.up { background: var(--up, #16a34a); }
.quick-dot.down { background: var(--down, #dc2626); }
.quick-empty { color: var(--muted); font-size: 12px; padding: 6px 0; }
.quick-gaps { margin-top: 12px; }
.quick-gaps ul { margin: 4px 0 0; padding-left: 18px; }
.quick-footer {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px solid var(--border-soft);
}
.quick-history { margin-top: 10px; font-size: 12px; }
.quick-history summary { cursor: pointer; color: var(--muted); }
.quick-history-row {
  display: grid;
  grid-template-columns: 90px 52px minmax(100px, 1fr) 110px 1fr;
  gap: 8px;
  padding: 5px 0;
  border-bottom: 1px dashed var(--border-soft);
}
.quick-history-row.head { color: var(--muted); font-size: 11px; }
.quick-history-row .up { color: var(--up, #16a34a); }
.quick-history-row .down { color: var(--down, #dc2626); }
.quick-history-row .flat { color: var(--muted); }
@media (max-width: 1100px) {
  .quick-hero { grid-template-columns: 1fr; }
  .quick-grid, .quick-grid-bottom { grid-template-columns: 1fr 1fr; }
}
@media (max-width: 720px) {
  .quick-grid, .quick-grid-bottom, .quick-scenario-list { grid-template-columns: 1fr; }
}
</style>
