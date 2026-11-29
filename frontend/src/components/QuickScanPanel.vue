<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api } from '../api'
import type { QuickScanRow, StockRef } from '../types'

const emit = defineEmits<{ (e: 'select', payload: StockRef): void }>()

const rows = ref<QuickScanRow[]>([])
const errors = ref<{ symbol: string; error: string }[]>([])
const loading = ref(false)
const error = ref('')

function pct(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—'
  return `${value > 0 ? '+' : ''}${value.toFixed(2)}%`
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
  if (loading.value) return
  loading.value = true
  error.value = ''
  try {
    const result = await api.quickWatchlist(50)
    rows.value = result.rows
    errors.value = result.errors
  } catch (exc) {
    const message = exc instanceof Error ? exc.message : String(exc)
    error.value =
      message.includes('404') || message.includes('Not Found')
        ? '接口不存在（404）：后端可能还没重启，尚未加载 /api/quick 路由。'
        : message
    rows.value = []
  } finally {
    loading.value = false
  }
}

function pick(row: QuickScanRow) {
  emit('select', { symbol: row.symbol, name: row.name })
}

onMounted(() => {
  void load()
})
</script>

<template>
  <section class="panel card quick-scan">
    <div class="research-head">
      <div>
        <h3 style="margin: 0">自选批量快诊</h3>
        <div class="sub-meta" style="margin-top: 4px">
          对自选逐只跑规则引擎，按技术阶段排序；零模型、秒级完成
        </div>
      </div>
      <button class="btn ghost" :disabled="loading" @click="load">
        {{ loading ? '扫描中…' : '扫描自选' }}
      </button>
    </div>

    <div v-if="error" class="error-bar" style="margin-top: 10px">{{ error }}</div>
    <div v-if="errors.length" class="warning-bar" style="margin-top: 10px">
      有 {{ errors.length }} 只标的读取失败：{{ errors.map((item) => item.symbol).join('、') }}
    </div>

    <div v-if="rows.length" class="quick-scan-table">
      <div class="quick-scan-row head">
        <span>标的</span>
        <span>阶段</span>
        <span>置信</span>
        <span>收盘</span>
        <span>T+5 上/震/下</span>
        <span>20日超额</span>
        <span>异动</span>
      </div>
      <button
        v-for="row in rows"
        :key="row.symbol"
        type="button"
        class="quick-scan-row"
        @click="pick(row)"
      >
        <span class="quick-scan-name">
          <strong>{{ row.name }}</strong>
          <span class="mono">{{ row.symbol }}</span>
        </span>
        <span>
          <span class="quick-stage-badge" :class="row.stage_rank > 0 ? 'up' : row.stage_rank < 0 ? 'down' : 'flat'">
            {{ row.stage_label }}
          </span>
        </span>
        <span>{{ row.stage_confidence }}</span>
        <span>{{ price(row.close) }}</span>
        <span class="quick-scan-probs">
          <span class="up">{{ row.prob_up }}%</span>
          <span class="flat">{{ row.prob_flat }}%</span>
          <span class="down">{{ row.prob_down }}%</span>
        </span>
        <span :class="tone(row.excess_20d)">{{ pct(row.excess_20d) }}</span>
        <span class="quick-scan-anomalies">{{ row.anomalies.join(' / ') || '—' }}</span>
      </button>
    </div>

    <div v-if="!error && !errors.length && !rows.length && !loading" class="loading" style="margin-top: 12px">
      自选为空，或还没有可扫描的标的。
    </div>
  </section>
</template>

<style scoped>
.quick-scan-table {
  margin-top: 10px;
  border: 1px solid var(--border-soft);
  border-radius: 10px;
  overflow: hidden;
}
.quick-scan-row {
  display: grid;
  grid-template-columns: minmax(140px, 1.4fr) minmax(110px, 1fr) 48px 80px 110px 80px minmax(80px, 1fr);
  gap: 8px;
  align-items: center;
  width: 100%;
  padding: 8px 10px;
  border: 0;
  border-bottom: 1px solid var(--border-soft);
  background: transparent;
  color: inherit;
  text-align: left;
  font-size: 12px;
  cursor: pointer;
}
.quick-scan-row:last-child { border-bottom: 0; }
.quick-scan-row:hover { background: var(--accent-soft); }
.quick-scan-row.head {
  background: var(--bg-soft);
  color: var(--muted);
  font-size: 11px;
  cursor: default;
}
.quick-scan-name { display: flex; flex-direction: column; gap: 1px; }
.quick-scan-name .mono { color: var(--muted); font-size: 10px; }
.quick-scan-probs { display: flex; gap: 5px; font-variant-numeric: tabular-nums; }
.quick-scan-probs .up { color: var(--up, #16a34a); }
.quick-scan-probs .down { color: var(--down, #dc2626); }
.quick-scan-probs .flat { color: var(--muted); }
.quick-scan-anomalies { color: var(--muted); font-size: 11px; }
.quick-stage-badge {
  display: inline-flex;
  padding: 1px 6px;
  border-radius: 999px;
  border: 1px solid var(--border);
  font-size: 11px;
}
.quick-stage-badge.up { color: var(--up, #16a34a); border-color: currentColor; }
.quick-stage-badge.down { color: var(--down, #dc2626); border-color: currentColor; }
.quick-stage-badge.flat { color: var(--muted); }
@media (max-width: 900px) {
  .quick-scan-row { grid-template-columns: 1.2fr 1fr 48px 80px; }
  .quick-scan-row > :nth-child(5), .quick-scan-row > :nth-child(6), .quick-scan-row > :nth-child(7) { display: none; }
}
</style>
