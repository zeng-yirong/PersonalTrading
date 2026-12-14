<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api } from '../api'
import type { FactorStatus, FactorZooItem, QualifiedCandidate } from '../types'

const emit = defineEmits<{ (e: 'backtest', name: string): void }>()

const loading = ref(false)
const error = ref('')
const notice = ref('')
const zoo = ref<FactorZooItem[]>([])
const summary = ref<Record<string, number>>({})
const statusFilter = ref<'' | FactorStatus>('')
const pool = ref<QualifiedCandidate[]>([])
const poolLoading = ref(false)

const statusText: Record<string, string> = {
  candidate: '候选',
  validated: '已验证',
  watch: '观察',
  champion: '正式',
  paused: '暂停',
  retired: '退役',
  rejected: '拒绝',
}
const statusTone: Record<string, string> = {
  candidate: 'flat',
  validated: 'up',
  watch: 'align-ok',
  champion: 'up',
  paused: 'flat',
  retired: 'down',
  rejected: 'down',
}

function messageOf(exc: unknown) {
  return exc instanceof Error ? exc.message : String(exc)
}

async function loadZoo() {
  try {
    const data = await api.factorZoo(statusFilter.value)
    zoo.value = data.factors
    summary.value = data.summary
  } catch (exc) {
    error.value = `因子动物园加载失败：${messageOf(exc)}`
  }
}

async function loadPool() {
  poolLoading.value = true
  try {
    const data = await api.factorQualifiedPool(200)
    pool.value = data.candidates
  } catch (exc) {
    error.value = `合格候选池加载失败：${messageOf(exc)}`
  } finally {
    poolLoading.value = false
  }
}

async function autoFillPool() {
  if (poolLoading.value) return
  poolLoading.value = true
  error.value = ''
  try {
    const result = await api.factorAutoPromoteQualified(10)
    notice.value = `候选池自动补位：${JSON.stringify(result).slice(0, 220)}`
    await Promise.all([loadPool(), loadZoo()])
  } catch (exc) {
    error.value = messageOf(exc)
  } finally {
    poolLoading.value = false
  }
}

async function promotePool(candidate: QualifiedCandidate) {
  if (poolLoading.value) return
  poolLoading.value = true
  error.value = ''
  try {
    await api.factorPromoteQualified(candidate.formula_hash)
    notice.value = `${candidate.formula_text} → validated`
    await Promise.all([loadPool(), loadZoo()])
  } catch (exc) {
    error.value = messageOf(exc)
  } finally {
    poolLoading.value = false
  }
}

function metric(value: unknown, digits = 3): string {
  return typeof value === 'number' && Number.isFinite(value) ? value.toFixed(digits) : '—'
}

function fmtPct(value: unknown): string {
  return typeof value === 'number' && Number.isFinite(value)
    ? `${value > 0 ? '+' : ''}${(value * 100).toFixed(2)}%`
    : '—'
}

function ageText(value: unknown): string {
  return typeof value === 'number' && Number.isFinite(value) ? `${value.toFixed(0)} 天` : '—'
}

function regimeText(item: FactorZooItem): string {
  const regimes = item.portfolio?.regimes
  if (!regimes) return ''
  const labels: Record<string, string> = { bull: '牛', bear: '熊', range: '震' }
  return Object.entries(regimes)
    .map(([name, stats]) => `${labels[name] ?? name}${stats.periods ?? 0}`)
    .join(' / ')
}

async function editNote(item: FactorZooItem) {
  const note = window.prompt(`备注 ${item.name}`, item.note ?? '')
  if (note === null) return
  try {
    await api.factorNote(item.name, note)
    await loadZoo()
  } catch (exc) {
    error.value = messageOf(exc)
  }
}

async function promote(name: string, status: string) {
  if (loading.value) return
  loading.value = true
  error.value = ''
  try {
    await api.factorPromote(name, status)
    notice.value = `${name} → ${statusText[status] ?? status}`
    await loadZoo()
  } catch (exc) {
    error.value = messageOf(exc)
  } finally {
    loading.value = false
  }
}

async function watch(name: string) {
  if (loading.value) return
  loading.value = true
  error.value = ''
  notice.value = '正在回测并进入观察（可能几十秒）…'
  try {
    const result = await api.factorWatch(name)
    notice.value = `${name} 观察结果：${JSON.stringify(result.metrics ?? result).slice(0, 180)}`
    await loadZoo()
  } catch (exc) {
    error.value = messageOf(exc)
  } finally {
    loading.value = false
  }
}

async function manageAll() {
  if (loading.value) return
  loading.value = true
  error.value = ''
  try {
    const result = await api.factorManageAll()
    notice.value = `全部管理完成：${JSON.stringify(result).slice(0, 260)}`
    await loadZoo()
  } catch (exc) {
    error.value = messageOf(exc)
  } finally {
    loading.value = false
  }
}

async function review() {
  if (loading.value) return
  loading.value = true
  error.value = ''
  try {
    const result = await api.factorReview()
    notice.value = `自动 review：${JSON.stringify(result).slice(0, 220)}`
    await loadZoo()
  } catch (exc) {
    error.value = messageOf(exc)
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  loadZoo()
  loadPool()
})
</script>

<template>
  <section class="panel card factor-zoo">
    <div class="research-head">
      <div>
        <h3 style="margin: 0">因子动物园</h3>
        <div class="sub-meta" style="margin-top: 4px">
          候选 → 已验证 → 观察 → 正式 → 退役；晋级/退役自动写事件，不需要人工审批
        </div>
      </div>
      <div style="display: flex; gap: 8px">
        <button class="btn ghost" :disabled="loading" @click="loadZoo">刷新</button>
        <button class="btn ghost" :disabled="loading" @click="manageAll">全部走一轮管理</button>
        <button class="btn ghost" :disabled="loading" @click="review">自动 review</button>
      </div>
    </div>

    <div class="lab-form" style="margin-top: 12px">
      <label>
        状态
        <select v-model="statusFilter" :disabled="loading" @change="loadZoo">
          <option value="">全部</option>
          <option value="validated">已验证</option>
          <option value="watch">观察</option>
          <option value="champion">正式</option>
          <option value="paused">暂停</option>
          <option value="retired">退役</option>
        </select>
      </label>
      <span class="sub-meta" style="margin: 0 0 6px">
        候选 {{ summary.candidate ?? 0 }}｜已验证 {{ summary.validated ?? 0 }}｜观察
        {{ summary.watch ?? 0 }}｜正式 {{ summary.champion ?? 0 }}｜退役
        {{ summary.retired ?? 0 }}
      </span>
    </div>

    <div v-if="error" class="error-bar" style="margin-top: 10px">{{ error }}</div>
    <div v-if="notice" class="sub-meta" style="margin-top: 8px">{{ notice }}</div>

    <div v-if="zoo.length" class="lab-table-wrap">
      <table class="screen-table">
        <thead>
          <tr>
            <th>因子</th>
            <th>状态</th>
            <th>类别</th>
            <th>方向</th>
            <th>OOS ICIR</th>
            <th>组合超额</th>
            <th>年龄</th>
            <th>Blocker</th>
            <th>生产</th>
            <th>公式</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in zoo" :key="item.name" class="screen-row">
            <td>
              <span class="factor-name">{{ item.label }}</span>
              <span class="factor-code mono">{{ item.name }}</span>
            </td>
            <td :class="statusTone[item.status]">{{ statusText[item.status] ?? item.status }}</td>
            <td>{{ item.category }}</td>
            <td class="mono">{{ item.direction > 0 ? '+' : item.direction }}</td>
            <td class="mono">{{ metric(item.oos?.icir) }}</td>
            <td class="mono">{{ fmtPct(item.portfolio?.excess_total) }}</td>
            <td class="mono">{{ ageText(item.age_days) }}</td>
            <td class="zoo-blocker" :title="item.last_event?.reason ?? ''">
              {{ item.blocker || '—' }}
              <span v-if="item.last_event?.created_at" class="sub-meta">
                {{ item.last_event.created_at.slice(0, 10) }}
              </span>
              <span v-if="regimeText(item)" class="sub-meta">
                市场状态 {{ regimeText(item) }}
              </span>
              <span v-if="item.watch" class="sub-meta">
                review {{ item.watch.review_count ?? 0 }} · 观察后
                {{ item.watch.forward_periods ?? 0 }} 期
                {{ fmtPct(item.watch.forward_excess) }}
              </span>
              <span v-if="item.note" class="sub-meta" :title="item.note">
                备注：{{ item.note.slice(0, 28) }}
              </span>
            </td>
            <td class="zoo-production">
              <template v-if="item.status === 'champion' && item.production">
                <span :class="item.production.ready ? 'up' : 'down'">
                  {{ item.production.ready ? '正常' : '异常' }}
                </span>
                <span class="sub-meta">
                  {{ item.production.latest_date ?? '—' }} · {{ fmtPct(item.production.coverage) }}
                </span>
              </template>
              <span v-else>—</span>
            </td>
            <td class="factor-formula" :title="item.formula_text">{{ item.formula_text }}</td>
            <td>
              <button class="btn ghost" :disabled="loading" @click="emit('backtest', item.name)">
                回测
              </button>
              <button
                v-if="item.status === 'validated'"
                class="btn ghost"
                :disabled="loading"
                @click="watch(item.name)"
              >
                观察
              </button>
              <button
                v-if="item.status === 'watch'"
                class="btn ghost"
                :disabled="loading"
                @click="promote(item.name, 'champion')"
              >
                晋级
              </button>
              <button class="btn ghost" :disabled="loading" @click="editNote(item)">
                备注
              </button>
              <button
                v-if="item.status !== 'retired' && item.status !== 'paused'"
                class="btn ghost"
                :disabled="loading"
                @click="promote(item.name, 'paused')"
              >
                暂停
              </button>
              <button
                v-if="item.status === 'paused'"
                class="btn ghost"
                :disabled="loading"
                @click="promote(item.name, 'watch')"
              >
                恢复
              </button>
              <button
                v-if="item.status !== 'retired'"
                class="btn ghost"
                :disabled="loading"
                @click="promote(item.name, 'retired')"
              >
                退役
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-else class="loading">还没有已验证因子；先在「自动挖掘」提交一个任务。</div>

    <div class="qualified-pool">
      <div class="research-head">
        <div>
          <h3 style="margin: 0">合格候选池</h3>
          <div class="sub-meta" style="margin-top: 4px">
            已通过 IS/OOS、FDR 和门槛，但尚未晋级到动物园的候选；可手动晋级。
          </div>
        </div>
        <div style="display: flex; gap: 8px">
          <button class="btn ghost" :disabled="poolLoading" @click="autoFillPool">
            自动补位本周名额
          </button>
          <button class="btn ghost" :disabled="poolLoading" @click="loadPool">
            {{ poolLoading ? '加载中…' : `刷新候选池（${pool.length}）` }}
          </button>
        </div>
      </div>

      <div v-if="pool.length" class="lab-table-wrap" style="margin-top: 10px">
        <table class="screen-table">
          <thead>
            <tr>
              <th>公式</th>
              <th>来源</th>
              <th>类别</th>
              <th>IS ICIR</th>
              <th>OOS ICIR</th>
              <th>全样本 IC</th>
              <th>任务</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in pool" :key="item.formula_hash" class="screen-row">
              <td class="factor-formula" :title="item.formula_text">{{ item.formula_text }}</td>
              <td>{{ item.job_source ?? '—' }}</td>
              <td>{{ item.metrics.family ?? '自动挖掘' }}</td>
              <td class="mono">{{ metric(item.metrics.is?.icir) }}</td>
              <td class="mono">{{ metric(item.metrics.oos?.icir) }}</td>
              <td class="mono">{{ metric(item.metrics.ic_mean, 4) }}</td>
              <td class="mono">#{{ item.job_id }} <span class="sub-meta">{{ item.job_batch ?? '' }}</span></td>
              <td>
                <button class="btn ghost" :disabled="poolLoading" @click="promotePool(item)">
                  晋级
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-else class="loading">暂无合格候选；先跑一次模板/GP/AI 挖掘。</div>
    </div>
  </section>
</template>

<style scoped>
.factor-zoo {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.qualified-pool {
  margin-top: 14px;
  padding-top: 14px;
  border-top: 1px solid var(--border);
}
.lab-form {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  align-items: flex-end;
}
.lab-form label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--muted);
}
.lab-form select {
  background: var(--bg-soft);
  border: 1px solid var(--border);
  color: var(--text);
  padding: 5px 8px;
  border-radius: 4px;
}
.lab-table-wrap {
  overflow: auto;
  border: 1px solid var(--border);
  border-radius: 6px;
}
.zoo-production {
  white-space: nowrap;
  font-size: 12px;
}
.zoo-production .sub-meta {
  display: block;
}
.zoo-blocker {
  max-width: 230px;
  white-space: normal;
  line-height: 1.35;
}
.factor-formula {
  max-width: 620px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: ui-monospace, SFMono-Regular, monospace;
  font-size: 11px;
}
</style>
