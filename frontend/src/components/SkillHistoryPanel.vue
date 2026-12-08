<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { api } from '../api'
import type { OpsSkill, OpsSkillDetail } from '../opsSkills'

const skills = ref<OpsSkill[]>([])
const detail = ref<OpsSkillDetail | null>(null)
const selectedId = ref('')
const selectedVersion = ref('')
const loading = ref(false)
const detailLoading = ref(false)
const error = ref('')
const detailError = ref('')

const current = computed(() => detail.value?.versions.find(item => item.version === selectedVersion.value))
const parent = computed(() => detail.value?.versions.find(item => item.version === current.value?.parent))
const orderedVersions = computed(() => [...(detail.value?.versions ?? [])].sort(
  (a, b) => Number(b.status === 'active') - Number(a.status === 'active'),
))

const SOURCE = { manifest: '项目清单', registry: '版本登记库', paper: '模拟持仓' }
const KIND = { validation: '验证运行', proposal: '候选提出', release: '发布记录', event: '进化事件' }
const LABELS = new Map(Object.entries({
  active: '当前生效', champion: '清单正式版', candidate: '候选', challenger: '候选',
  released: '已发布', recorded: '历史 / 已登记', blocked: '已隔离', testing: '验证中',
  ready: '待发布', rejected: '未通过', stale: '基线已变更', rolled_back: '已回滚',
  running: '运行中', expired: '已超时', pass: '通过', published: '已晋级',
  retain: '保留基线', insufficient_evidence: '证据不足', publish: '晋级', rollback: '回滚',
}))
const ROLES = new Map(Object.entries({
  portfolio: '组合决策', trader: '交易员', risk_manager: '风控', topic: '主题研究',
  strategy_compose: '策略生成', backtest: '回测评审', factor: '因子评审', review: '复盘',
  manual: '手动持仓顾问',
}))

function messageOf(exc: unknown) {
  return exc instanceof Error ? exc.message : String(exc)
}

function label(value: string) {
  return LABELS.get(value) ?? value
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    skills.value = await api.opsSkills()
    if (!skills.value.some(item => item.id === selectedId.value)) {
      selectedId.value = skills.value[0]?.id ?? ''
    } else {
      await loadDetail(selectedId.value)
    }
  } catch (exc) {
    error.value = messageOf(exc)
  } finally {
    loading.value = false
  }
}

let requestId = 0
async function loadDetail(id: string) {
  const request = ++requestId
  detail.value = null
  detailError.value = ''
  detailLoading.value = Boolean(id)
  if (!id) return
  try {
    const result = await api.opsSkillDetail(id)
    if (request !== requestId) return
    detail.value = result
    selectedVersion.value = result.skill.version
    // Keep the catalog badge consistent if a release happened between reads.
    skills.value = skills.value.map(item => item.id === id ? result.skill : item)
  } catch (exc) {
    if (request === requestId) detailError.value = messageOf(exc)
  } finally {
    if (request === requestId) detailLoading.value = false
  }
}

watch(selectedId, loadDetail)
onMounted(load)
</script>

<template>
  <section class="skill-pane">
    <header class="skill-head">
      <div>
        <h4>Skill 版本与进化</h4>
        <div class="sub-meta">查看当前规则、验证证据与历史调用。此处只读，不提供发布或回滚操作。</div>
      </div>
      <button class="btn ghost" :disabled="loading || detailLoading" @click="load">刷新 Skill</button>
    </header>
    <p v-if="error" class="error-bar" role="alert">Skill 列表加载失败：{{ error }}</p>
    <p v-else-if="loading && !skills.length" class="loading">正在读取 Skill 列表…</p>
    <p v-else-if="!skills.length" class="sub-meta">没有已配置的 Skill。</p>
    <div v-if="skills.length" class="skill-grid">
      <nav class="skill-nav" aria-label="Skill 列表">
        <button v-for="item in skills" :key="item.id" type="button" class="skill-item"
          :aria-pressed="selectedId === item.id" @click="selectedId = item.id">
          <strong>{{ item.id }}</strong>
          <span class="sub-meta">{{ item.roles.map(role => ROLES.get(role) ?? role).join(' / ') }}</span>
          <span class="badge">{{ item.warning ? '指针异常' : item.version }}</span>
          <span class="sub-meta">最近发布 / 回滚：{{ item.last_change?.slice(0, 10) ?? '未记录' }}</span>
        </button>
      </nav>

      <div class="skill-content">
        <p v-if="detailLoading" class="loading">正在读取版本与进化记录…</p>
        <p v-else-if="detailError" class="error-bar" role="alert">Skill 详情加载失败：{{ detailError }}</p>
        <template v-else-if="detail">
          <h4>{{ detail.skill.id }} · {{ detail.skill.warning && detail.skill.source === 'manifest' ? '清单回退' : '当前生效' }} {{ detail.skill.version }}</h4>
          <p>{{ detail.skill.summary }}</p>
          <p v-if="detail.skill.warning" class="warning-bar">{{ detail.skill.warning }}</p>

          <label class="skill-version">
            <strong>查看版本</strong>
            <select v-model="selectedVersion" class="skill-select">
              <option v-for="item in orderedVersions" :key="item.version" :value="item.version">
                {{ item.version }} · {{ item.status === 'active' && detail.skill.warning && detail.skill.source === 'manifest' ? '只读回退' : label(item.status) }}
              </option>
            </select>
          </label>
          <div v-if="current" :key="current.version" class="skill-version-info">
            <p class="sub-meta">{{ SOURCE[current.source] }} · 父版本：{{ current.parent ?? '未记录' }}</p>
            <p v-if="current.summary && current.summary !== detail.skill.summary">{{ current.summary }}</p>
            <p v-if="current.reason">改动原因：{{ current.reason }}</p>
            <details>
              <summary>查看正文</summary>
              <pre>{{ current.body }}</pre>
            </details>
            <details v-if="parent">
              <summary>与父版本 {{ parent.version }} 对照</summary>
              <div class="skill-compare">
                <div><strong>{{ parent.version }} · 父版本</strong><pre>{{ parent.body }}</pre></div>
                <div><strong>{{ current.version }} · 所选版本</strong><pre>{{ current.body }}</pre></div>
              </div>
            </details>
            <p v-else-if="current.parent" class="sub-meta">此库没有保存父版本正文。</p>
          </div>

          <h4>进化时间线 <span class="sub-meta">最近 40 条</span></h4>
          <p v-if="!detail.history.length" class="sub-meta">未记录验证、发布或回滚事件。</p>
          <ol v-else class="skill-history">
            <li v-for="event in detail.history" :key="event.key">
              <div class="skill-event-head">
                <strong>{{ KIND[event.kind] }}</strong>
                <span v-if="event.state" class="badge">{{ label(event.state) }}</span>
                <span class="sub-meta">{{ SOURCE[event.source] }} · {{ event.at }}{{ event.kind === 'validation' ? ' 开始' : '' }}</span>
              </div>
              <div v-if="event.baseline || event.challenger || event.run_id != null" class="sub-meta">
                <span v-if="event.baseline">基线 / 原版本 {{ event.baseline }}　</span>
                <span v-if="event.challenger">候选 / 目标版本 {{ event.challenger }}　</span>
                <span v-if="event.run_id != null">验证 #{{ event.run_id }}</span>
              </div>
              <div v-if="event.reason">{{ event.reason }}</div>
              <div v-if="event.metrics" class="sub-meta">
                <span v-if="event.metrics.contexts != null">留出样本 {{ event.metrics.contexts }}　</span>
                <span v-if="event.metrics.delta_per_10_slots != null">每 10 个名额得分差 {{ event.metrics.delta_per_10_slots.toFixed(2) }}　</span>
                <span v-if="event.metrics.ci95?.length">95% 区间 {{ event.metrics.ci95.map(x => x.toFixed(2)).join(' 至 ') }}　</span>
                <span v-if="event.metrics.confirmation">独立确认：{{ label(event.metrics.confirmation) }}　</span>
                <span v-if="event.metrics.pairs != null">有效配对 {{ event.metrics.pairs }}　</span>
                <span v-if="event.metrics.changed != null">决策有变化 {{ event.metrics.changed }}　</span>
                <span v-if="event.metrics.mean_edge_bps != null">平均差 {{ event.metrics.mean_edge_bps }} bps</span>
              </div>
            </li>
          </ol>

          <h4>实际调用 <span class="sub-meta">最近 40 条</span></h4>
          <p v-if="!detail.calls.length" class="sub-meta">未记录实际调用，不用当前版本回填。</p>
          <div v-else class="screen-table-wrap">
            <table class="screen-table">
              <thead><tr><th>时间</th><th>模块</th><th>关联记录</th><th>调用版本</th></tr></thead>
              <tbody>
                <tr v-for="(call, index) in detail.calls" :key="index">
                  <td>{{ call.created_at }}</td><td>{{ call.module }}</td>
                  <td>{{ call.ref_id != null ? `#${call.ref_id}` : '—' }}</td><td>{{ call.version }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </template>
      </div>
    </div>
  </section>
</template>

<style scoped>
.skill-pane { padding-top: 12px; }
.skill-head, .skill-event-head, .skill-version { display: flex; flex-wrap: wrap; gap: 8px 12px; align-items: center; }
.skill-head { justify-content: space-between; margin-bottom: 16px; }
.skill-pane h4 { margin: 0 0 6px; }
.skill-grid { display: grid; grid-template-columns: minmax(155px, 215px) minmax(0, 1fr); gap: 20px; }
.skill-nav { display: grid; gap: 6px; align-content: start; }
.skill-item, .skill-select { color: inherit; font: inherit; background: var(--panel, transparent); border: 1px solid var(--border, #617080); border-radius: 8px; padding: 8px 10px; }
.skill-item { cursor: pointer; display: grid; gap: 3px; padding: 10px; text-align: left; justify-items: start; overflow-wrap: anywhere; }
.skill-item[aria-pressed="true"] { border-color: var(--accent, #578bff); box-shadow: inset 3px 0 var(--accent, #578bff); }
.skill-version-info { margin-bottom: 20px; }
.skill-version-info details { margin-top: 8px; }
.skill-version-info summary { cursor: pointer; }
.skill-version-info pre { white-space: pre-wrap; overflow-wrap: anywhere; margin: 8px 0; padding: 10px; border: 1px solid var(--border, #617080); border-radius: 6px; }
.skill-compare { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; margin-top: 8px; }
.skill-history { list-style: none; padding: 0; margin: 0 0 20px; }
.skill-history li { padding: 10px 0; border-bottom: 1px solid var(--border, #617080); overflow-wrap: anywhere; }
@media (max-width: 680px) {
  .skill-grid, .skill-compare { grid-template-columns: minmax(0, 1fr); }
  .skill-nav { grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); }
}
</style>
