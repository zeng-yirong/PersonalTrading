<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api } from '../api'
import type { GovernanceItem, GovernanceResponse, GovernanceStatus } from '../types'

const loading = ref(false)
const reviewing = ref(false)
const error = ref('')
const notice = ref('')
const factors = ref<GovernanceItem[]>([])
const meta = ref<GovernanceResponse | null>(null)
const query = ref('')
const category = ref('')
const source = ref('')
const statusFilter = ref<'' | GovernanceStatus>('')
const selected = ref<GovernanceItem | null>(null)
type SortKey =
  | 'name'
  | 'category'
  | 'source'
  | 'direction'
  | 'latest_ic'
  | 'latest_icir'
  | 'latest_t'
  | 'latest_spread'
  | 'governance'
const sortKey = ref<SortKey>('latest_icir')
const sortDir = ref<'asc' | 'desc'>('desc')

const sourceLabel: Record<string, string> = {
  panel: '面板因子',
  zoo: '自动挖掘',
  production: '生产因子',
  alpha158: 'Alpha158',
  academic: '学术因子',
  gtja: 'GTJA191',
  fundamental: '基本面/事件',
}
const statusLabel: Record<GovernanceStatus, string> = {
  qualified: '合格',
  watch: '观察',
  paused: '停用',
}
const statusChoices = computed(() =>
  Object.entries(meta.value?.statuses ?? statusLabel) as Array<[GovernanceStatus, string]>,
)

const categories = computed(() =>
  Array.from(new Set(factors.value.map((item) => item.category))).sort(),
)
const sources = computed(() =>
  Array.from(new Set(factors.value.map((item) => item.source || 'panel'))).sort(),
)

function sortValue(item: GovernanceItem, key: SortKey): string | number | null {
  if (key === 'name') return item.label || item.name
  if (key === 'category') return item.category
  if (key === 'source') return item.source || 'panel'
  if (key === 'direction') return item.direction
  if (key === 'governance') return item.governance_status
  if (key === 'latest_ic') return latest(item, 'ic_mean')
  if (key === 'latest_icir') return latest(item, 'icir')
  if (key === 'latest_t') return latest(item, 't_stat')
  return latest(item, 'spread_pct')
}

function toggleSort(key: SortKey) {
  if (sortKey.value === key) {
    sortDir.value = sortDir.value === 'asc' ? 'desc' : 'asc'
  } else {
    sortKey.value = key
    sortDir.value = key === 'name' || key === 'category' || key === 'source' ? 'asc' : 'desc'
  }
}

function sortMark(key: SortKey): string {
  if (sortKey.value !== key) return ''
  return sortDir.value === 'asc' ? ' ↑' : ' ↓'
}

const rows = computed(() => {
  const text = query.value.trim().toLowerCase()
  const filtered = factors.value.filter((item) => {
    if (category.value && item.category !== category.value) return false
    if (source.value && (item.source || 'panel') !== source.value) return false
    if (statusFilter.value && item.governance_status !== statusFilter.value) return false
    if (!text) return true
    return `${item.name} ${item.label} ${item.note} ${item.governance_note}`
      .toLowerCase().includes(text)
  })
  return [...filtered].sort((left, right) => {
    const a = sortValue(left, sortKey.value)
    const b = sortValue(right, sortKey.value)
    if (a === null && b === null) return 0
    if (a === null) return 1
    if (b === null) return -1
    const base = typeof a === 'string' && typeof b === 'string'
      ? a.localeCompare(b, 'zh-CN')
      : Number(a) - Number(b)
    return sortDir.value === 'asc' ? base : -base
  })
})

function directionText(value: number): string {
  if (value > 0) return '越大越好'
  if (value < 0) return '越小越好'
  return '无先验'
}

function latest(item: GovernanceItem, key: keyof NonNullable<GovernanceItem['latest']>): number | null {
  const value = item.latest?.[key]
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function fmt(value: number | null, digits = 3): string {
  return value === null ? '—' : value.toFixed(digits)
}

function fmtPct(value: number | null): string {
  return value === null ? '—' : `${value > 0 ? '+' : ''}${value.toFixed(2)}%`
}


async function load() {
  loading.value = true
  error.value = ''
  try {
    const data = await api.factorGovernance()
    meta.value = data
    factors.value = data.factors
    if (selected.value) {
      selected.value = data.factors.find((item) => item.name === selected.value?.name) ?? null
    }
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    loading.value = false
  }
}

async function changeStatus(item: GovernanceItem) {
  try {
    await api.factorGovernanceUpdate(item.name, { status: item.governance_status })
    notice.value = `${item.name} → ${statusLabel[item.governance_status] ?? item.governance_status}`
    await load()
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : String(exc)
    await load()
  }
}

async function autoReview() {
  if (reviewing.value) return
  reviewing.value = true
  error.value = ''
  try {
    const result = await api.factorGovernanceReview()
    notice.value = `自动治理评估完成：${JSON.stringify(result).slice(0, 220)}`
    await load()
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    reviewing.value = false
  }
}

async function editGovernance(item: GovernanceItem) {
  const note = window.prompt(`备注 ${item.name}`, item.governance_note ?? '')
  if (note === null) return
  const owner = window.prompt(`负责人 ${item.name}`, item.governance_owner ?? '')
  if (owner === null) return
  try {
    await api.factorGovernanceUpdate(item.name, { note, owner })
    notice.value = `${item.name} 负责人/备注已更新`
    await load()
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : String(exc)
  }
}

onMounted(load)
</script>

<template>
  <section class="panel card factor-library">
    <div class="research-head">
      <div>
        <h3 style="margin: 0">因子库</h3>
        <div class="sub-meta" style="margin-top: 4px">
          全库因子目录与治理：面板、导入、自动挖掘、生产因子；只有「合格」可用于组合回测
        </div>
      </div>
      <div style="display: flex; gap: 8px">
        <button class="btn ghost" :disabled="reviewing || loading" @click="autoReview">
          {{ reviewing ? '评估中…' : '自动治理评估' }}
        </button>
        <button class="btn ghost" :disabled="loading" @click="load">
          {{ loading ? '加载中…' : '刷新' }}
        </button>
      </div>
    </div>

    <div v-if="error" class="error-bar" style="margin-top: 10px">{{ error }}</div>
    <div v-if="notice" class="sub-meta" style="margin-top: 8px">{{ notice }}</div>

    <div class="lab-form" style="margin-top: 12px">
      <label>
        搜索
        <input v-model="query" type="text" placeholder="名称 / 标签 / 说明" />
      </label>
      <label>
        类别
        <select v-model="category">
          <option value="">全部</option>
          <option v-for="item in categories" :key="item" :value="item">{{ item }}</option>
        </select>
      </label>
      <label>
        来源
        <select v-model="source">
          <option value="">全部</option>
          <option v-for="item in sources" :key="item" :value="item">
            {{ sourceLabel[item] ?? item }}
          </option>
        </select>
      </label>
      <label>
        治理状态
        <select v-model="statusFilter">
          <option value="">全部</option>
          <option v-for="[value, label] in statusChoices" :key="value" :value="value">
            {{ label }}
          </option>
        </select>
      </label>
      <span class="sub-meta" style="margin: 0 0 6px">
        共 {{ factors.length }} 个，当前显示 {{ rows.length }} 个
        <template v-if="meta">
          ｜合格 {{ meta.counts.qualified ?? 0 }}｜观察 {{ meta.counts.watch ?? 0 }}｜停用
          {{ meta.counts.paused ?? 0 }}
        </template>
      </span>
    </div>

    <div class="screen-table-wrap factor-library-wrap">
      <table class="screen-table factor-library-table">
        <colgroup>
          <col style="width: 18%" />
          <col style="width: 7%" />
          <col style="width: 8%" />
          <col style="width: 6%" />
          <col style="width: 8%" />
          <col style="width: 7%" />
          <col style="width: 6%" />
          <col style="width: 8%" />
          <col style="width: 10%" />
          <col style="width: 8%" />
          <col style="width: 14%" />
        </colgroup>
        <thead>
          <tr>
            <th class="sortable" @click="toggleSort('name')">因子{{ sortMark('name') }}</th>
            <th class="sortable" @click="toggleSort('category')">类别{{ sortMark('category') }}</th>
            <th class="sortable" @click="toggleSort('source')">来源{{ sortMark('source') }}</th>
            <th class="sortable" @click="toggleSort('direction')">方向{{ sortMark('direction') }}</th>
            <th class="sortable" @click="toggleSort('latest_ic')">最新IC{{ sortMark('latest_ic') }}</th>
            <th class="sortable" @click="toggleSort('latest_icir')">ICIR{{ sortMark('latest_icir') }}</th>
            <th class="sortable" @click="toggleSort('latest_t')">t值{{ sortMark('latest_t') }}</th>
            <th class="sortable" @click="toggleSort('latest_spread')">分层价差{{ sortMark('latest_spread') }}</th>
            <th class="sortable" @click="toggleSort('governance')">治理{{ sortMark('governance') }}</th>
            <th>生产</th>
            <th>说明</th>
          </tr>
        </thead>
        <tbody>
          <template v-for="item in rows" :key="item.name">
            <tr
              class="screen-row"
              :class="{ 'factor-row-active': selected?.name === item.name }"
              @click="selected = selected?.name === item.name ? null : item"
            >
              <td>
                <span class="factor-name">{{ item.label }}</span>
                <span class="factor-code mono">{{ item.name }}</span>
              </td>
              <td>{{ item.category }}</td>
              <td>
                <span class="factor-tag">{{ sourceLabel[item.source || 'panel'] ?? item.source }}</span>
              </td>
              <td>{{ directionText(item.direction) }}</td>
              <td class="mono">{{ fmt(latest(item, 'ic_mean'), 4) }}</td>
              <td class="mono">{{ fmt(latest(item, 'icir'), 3) }}</td>
              <td class="mono">{{ fmt(latest(item, 't_stat'), 2) }}</td>
              <td class="mono">{{ fmtPct(latest(item, 'spread_pct')) }}</td>
              <td @click.stop>
                <select
                  v-model="item.governance_status"
                  class="governance-select"
                  @change="changeStatus(item)"
                >
                  <option v-for="[value, label] in statusChoices" :key="value" :value="value">
                    {{ label }}
                  </option>
                </select>
              </td>
              <td>
                <span :class="item.in_production ? 'up' : 'flat'">
                  {{ item.in_production ? '已落生产' : '—' }}
                </span>
              </td>
              <td class="factor-library-note" :title="item.note">{{ item.note }}</td>
            </tr>

            <tr v-if="selected?.name === item.name" class="factor-detail-row">
              <td colspan="11">
                <div class="factor-detail">
                  <div class="factor-detail-head">
                    <div>
                      <div class="factor-detail-title">
                        <strong>{{ selected.label }}</strong>
                        <span class="factor-code mono">{{ selected.name }}</span>
                        <span class="factor-tag">
                          {{ sourceLabel[selected.source || 'panel'] ?? selected.source }}
                        </span>
                      </div>
                      <div class="factor-tags">
                        <span class="factor-tag">{{ selected.category }}</span>
                        <span class="factor-tag">方向：{{ directionText(selected.direction) }}</span>
                        <span v-if="selected.source === 'zoo'" class="factor-tag">自动挖掘已验证</span>
                      </div>
                    </div>
                    <button class="btn ghost" @click.stop="selected = null">收起</button>
                  </div>

                  <div class="factor-detail-meta">
                    <span>代码 {{ selected.name }}</span>
                    <span>来源 {{ sourceLabel[selected.source || 'panel'] ?? selected.source }}</span>
                    <span>类别 {{ selected.category }}</span>
                    <span>先验 {{ directionText(selected.direction) }}</span>
                    <span v-if="selected.recommended">
                      推荐 {{ selected.recommended.rebalance }}/{{ selected.recommended.horizon }}
                    </span>
                    <span>治理 {{ statusLabel[selected.governance_status] }}</span>
                    <span>负责人 {{ selected.governance_owner || '—' }}</span>
                    <span>生产 {{ selected.in_production ? '已落生产' : '未落生产' }}</span>
                    <button class="btn ghost" @click.stop="editGovernance(selected)">编辑治理</button>
                  </div>

                  <div v-if="selected.latest" class="factor-detail-meta">
                    <span>最近评估 #{{ selected.latest.run_id }}</span>
                    <span>
                      {{ selected.latest.rebalance ?? '—' }}日截面 ·
                      {{ selected.latest.horizon ?? '—' }}日前瞻
                    </span>
                    <span>有效期 {{ selected.latest.n_dates ?? '—' }}</span>
                    <span>覆盖 {{ selected.latest.coverage == null ? '—' : `${(selected.latest.coverage * 100).toFixed(1)}%` }}</span>
                    <span>正IC {{ selected.latest.positive_ratio == null ? '—' : `${selected.latest.positive_ratio.toFixed(0)}%` }}</span>
                  </div>
                  <div v-else class="factor-detail-meta">
                    <span>最新一次因子评估没有包含这个因子</span>
                  </div>

                  <div v-if="selected.governance_note" class="factor-detail-note">
                    <div class="sub-meta" style="margin: 0 0 4px">治理备注</div>
                    <p>{{ selected.governance_note }}</p>
                  </div>

                  <div class="factor-detail-note">
                    <div class="sub-meta" style="margin: 0 0 4px">
                      {{ selected.source === 'zoo' ? '公式' : '说明' }}
                    </div>
                    <p>{{ selected.note }}</p>
                  </div>
                </div>
              </td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>

    <div v-if="!loading && !rows.length" class="loading">没有匹配的因子。</div>
  </section>
</template>

<style scoped>
.factor-library {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.factor-library-wrap {
  max-height: 620px;
}
.factor-library-table {
  table-layout: fixed;
  width: 100%;
  white-space: normal;
}
.factor-library-table th,
.factor-library-table td {
  white-space: normal;
  word-break: break-word;
  vertical-align: top;
}
.factor-library-table th:nth-child(9),
.factor-library-table td:nth-child(9) {
  text-align: left;
}
.factor-library-table th.sortable {
  cursor: pointer;
  user-select: none;
  white-space: nowrap;
}
.factor-library-table th.sortable:hover {
  color: var(--text);
}
.factor-library-note {
  color: var(--muted);
  font-size: 12px;
  line-height: 1.45;
}
.governance-select {
  width: 100%;
  background: var(--bg-soft);
  border: 1px solid var(--border);
  color: var(--text);
  padding: 3px 5px;
  border-radius: 4px;
  font-size: 12px;
}
.factor-library-wrap .screen-row {
  cursor: pointer;
}
.factor-detail-row td {
  padding: 0;
  background: var(--bg-soft);
}
.factor-detail-row .factor-detail {
  border: none;
  border-top: 1px solid var(--border);
  border-radius: 0;
  padding: 12px;
  background: var(--bg-soft);
}
.factor-detail {
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 12px;
  background: var(--bg-soft);
}
.factor-detail-head {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  align-items: flex-start;
}
.factor-detail-title {
  display: flex;
  gap: 8px;
  align-items: baseline;
  flex-wrap: wrap;
}
.factor-detail-title strong {
  font-size: 15px;
}
.factor-detail-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
  margin-top: 10px;
  color: var(--muted);
  font-size: 12px;
}
.factor-detail-note {
  margin-top: 10px;
  border-top: 1px dashed var(--border);
  padding-top: 8px;
}
.factor-detail-note p {
  margin: 0;
  color: var(--text-soft);
  line-height: 1.7;
  white-space: pre-wrap;
}
</style>
