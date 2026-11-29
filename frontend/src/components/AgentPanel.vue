<script setup lang="ts">
import DOMPurify from 'dompurify'
import { marked } from 'marked'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { api } from '../api'
import type {
  AgentCalibration,
  AgentEvent,
  AgentEvidence,
  AgentNodeState,
  AgentRunSummary,
  AgentUsage,
} from '../types'

const props = defineProps<{ symbol: string | null; name: string }>()

const running = ref(false)
const nodes = ref<AgentNodeState[]>([])
const report = ref('')
const error = ref('')
const usage = ref<AgentUsage | null>(null)
const verdict = ref<Record<string, any> | null>(null)
const consensus = ref<Record<string, any> | null>(null)
const plan = ref<Record<string, any> | null>(null)
const evidence = ref<AgentEvidence[]>([])
const memoryItems = ref<Array<Record<string, any>>>([])
const experienceItems = ref<Array<Record<string, any>>>([])
const asOf = ref('')
const reportTab = ref('conclusion')
const durationMs = ref(0)
const rounds = ref(2)
const runId = ref<number | null>(null)
const skillVersion = ref('')
const history = ref<AgentRunSummary[]>([])
const previous = ref<AgentRunSummary | null>(null)
const calibration = ref<AgentCalibration | null>(null)
const stageText = ref('')

const REPORT_GROUPS = [
  { key: 'conclusion', label: '结论', titles: ['结论', '决策体检（自动校验）'] },
  { key: 'debate', label: '辩论', titles: ['分析师观点', '多空辩论'] },
  { key: 'trader', label: '交易员', titles: ['交易员草案（基准）', '目标与赔率（推算）'] },
  { key: 'risk', label: '风控', titles: ['风控审查'] },
  { key: 'data', label: '数据', titles: ['数据快照', '运行异常'] },
]

interface ReportSection {
  title: string
  body: string
}

const reportSections = computed<ReportSection[]>(() => {
  const lines = (report.value || '').split(/\r?\n/)
  const sections: ReportSection[] = []
  let title = ''
  let buffer: string[] = []
  const push = () => {
    if (title) sections.push({ title, body: buffer.join('\n').trim() })
  }
  for (const line of lines) {
    const match = /^##\s+(.+)$/.exec(line)
    if (match) {
      push()
      title = match[1].trim()
      buffer = []
    } else if (title) {
      buffer.push(line)
    }
  }
  push()
  return sections
})

const visibleReport = computed(() => {
  const group = REPORT_GROUPS.find((item) => item.key === reportTab.value)
  if (!group) return ''
  return reportSections.value
    .filter((section) => group.titles.includes(section.title))
    .map((section) => `## ${section.title}\n${section.body}`)
    .join('\n\n')
})

const positionAdvice = computed(() => {
  const advice = verdict.value?.position_advice
  const rows: Array<{ key: string; label: string; action: string; target: number | string; advice: string }> = []
  if (!advice || typeof advice !== 'object') return rows
  const labels: Array<[string, string]> = [
    ['empty', '空仓（0%）'],
    ['light', '轻仓（1%–30%）'],
    ['heavy', '重仓（>30%）'],
  ]
  for (const [key, label] of labels) {
    const item = (advice as Record<string, any>)[key]
    if (!item || typeof item !== 'object') continue
    rows.push({
      key,
      label,
      action: item.action || '—',
      target: item.target_position_pct ?? '—',
      advice: item.advice || '—',
    })
  }
  return rows
})

const diffRows = computed(() => {
  const before = previous.value
  if (!before) return []
  const rows: Array<{ label: string; before: string; after: string }> = []
  const text = (value: unknown, suffix = '') =>
    value === null || value === undefined || value === '' ? '—' : `${value}${suffix}`
  const add = (label: string, oldValue: unknown, newValue: unknown, suffix = '') => {
    const left = text(oldValue, suffix)
    const right = text(newValue, suffix)
    if (left !== right) rows.push({ label, before: left, after: right })
  }
  add('研究结论', before.consensus?.verdict, consensus.value?.verdict)
  add('风控裁定', before.verdict?.decision, verdict.value?.decision)
  add('最终仓位', before.verdict?.final_position_pct, verdict.value?.final_position_pct, '%')
  add('目标价', before.plan?.target_price, plan.value?.target_price)
  add('止损价', before.plan?.stop_price, plan.value?.stop_price)
  add('研究置信', before.consensus?.confidence, consensus.value?.confidence)
  return rows
})

let source: EventSource | null = null

function messageOf(exc: unknown) {
  return exc instanceof Error ? exc.message : String(exc)
}

function render(content: string) {
  const html = marked.parse(content) as string
  return DOMPurify.sanitize(html)
}

function priceText(value: unknown): string {
  if (value === null || value === undefined || value === '') return '—'
  const number = Number(value)
  if (!Number.isFinite(number)) return String(value)
  return number.toLocaleString('zh-CN', { maximumFractionDigits: 2 })
}

function pctText(value: unknown): string {
  if (value === null || value === undefined || value === '') return '—'
  const number = Number(value)
  if (!Number.isFinite(number)) return String(value)
  return `${number > 0 ? '+' : ''}${number.toFixed(2)}%`
}

function close() {
  if (source) {
    source.close()
    source = null
  }
}

function upsertNode(event: AgentEvent) {
  const key = event.node || event.label || ''
  if (!key) return
  const existing = nodes.value.find((item) => item.node === key)
  if (existing) {
    existing.status = event.type === 'node_end' ? (event.status === 'error' ? 'error' : 'ok') : 'running'
    if (event.message) existing.message = event.message
    if (event.duration_ms !== undefined) existing.durationMs = event.duration_ms
    if (event.tokens !== undefined) existing.tokens = event.tokens
    if (event.calls !== undefined) existing.calls = event.calls
    return
  }
  nodes.value.push({
    node: key,
    label: event.label || key,
    status: event.type === 'node_end' ? (event.status === 'error' ? 'error' : 'ok') : 'running',
    message: event.message,
    durationMs: event.duration_ms,
    tokens: event.tokens,
    calls: event.calls,
  })
}

function handle(event: AgentEvent) {
  switch (event.type) {
    case 'stage':
      stageText.value = event.message || ''
      break
    case 'run_start':
      stageText.value = `开始分析 ${event.name || ''}（截止 ${event.as_of || ''}）`
      skillVersion.value = event.skill_version || ''
      asOf.value = event.as_of || ''
      plan.value = null
      evidence.value = []
      memoryItems.value = []
      experienceItems.value = []
      reportTab.value = 'conclusion'
      break
    case 'node_start':
    case 'node_end':
      upsertNode(event)
      break
    case 'run_end':
      report.value = event.report || ''
      usage.value = event.usage || null
      verdict.value = event.verdict || null
      consensus.value = event.consensus || null
      plan.value = event.plan || null
      evidence.value = event.evidence || []
      memoryItems.value = event.memory || []
      experienceItems.value = event.experience || []
      asOf.value = event.as_of || asOf.value
      reportTab.value = 'conclusion'
      durationMs.value = event.duration_ms || 0
      runId.value = event.run_id ?? null
      running.value = false
      stageText.value = ''
      close()
      void loadHistory()
      if (runId.value) void loadPrevious(runId.value)
      break
    case 'error':
      error.value = event.message || '运行失败'
      running.value = false
      stageText.value = ''
      close()
      break
  }
}

function start() {
  if (!props.symbol || running.value) return
  close()
  running.value = true
  error.value = ''
  report.value = ''
  usage.value = null
  verdict.value = null
  consensus.value = null
  plan.value = null
  evidence.value = []
  memoryItems.value = []
  experienceItems.value = []
  asOf.value = ''
  reportTab.value = 'conclusion'
  previous.value = null
  nodes.value = []
  stageText.value = '读取本地面板数据…'

  source = new EventSource(api.agentStreamUrl(props.symbol, rounds.value))
  for (const type of ['stage', 'run_start', 'node_start', 'node_end', 'run_end', 'error']) {
    source.addEventListener(type, (raw) => {
      try {
        handle(JSON.parse((raw as MessageEvent).data) as AgentEvent)
      } catch (exc) {
        error.value = `事件解析失败：${messageOf(exc)}`
      }
    })
  }
  source.onerror = () => {
    if (running.value) {
      error.value = '连接中断：请确认后端在运行；若已生成报告，刷新历史记录查看'
      running.value = false
    }
    close()
  }
}

function cancel() {
  if (!running.value) return
  running.value = false
  close()
  stageText.value = '已取消；后端会在连接断开后停止本轮。'
}

async function loadHistory() {
  if (!props.symbol) return
  try {
    const result = await api.agentRuns(props.symbol)
    history.value = result.runs
  } catch {
    history.value = []
  }
}

async function loadPrevious(currentId: number) {
  previous.value = null
  if (!props.symbol || !currentId) return
  try {
    const result = await api.agentRuns(props.symbol)
    const candidate = result.runs
      .filter((item) => item.id < currentId)
      .sort((a, b) => b.id - a.id)[0]
    if (!candidate) return
    previous.value = await api.agentRun(candidate.id)
  } catch {
    previous.value = null
  }
}

async function loadCalibration() {
  try {
    calibration.value = await api.agentCalibration(365)
  } catch {
    calibration.value = null
  }
}

async function openRun(id: number) {
  try {
    const item = await api.agentRun(id)
    report.value = item.report || ''
    verdict.value = item.verdict || null
    consensus.value = item.consensus || null
    plan.value = item.plan || null
    evidence.value = item.evidence || []
    memoryItems.value = item.context?.memory || []
    experienceItems.value = item.context?.experience || []
    skillVersion.value = item.skill_version || ''
    asOf.value = item.context?.as_of || item.as_of || ''
    usage.value = item.usage
    durationMs.value = item.duration_ms || 0
    runId.value = item.id
    reportTab.value = 'conclusion'
    nodes.value = []
    error.value = ''
    void loadPrevious(item.id)
  } catch (exc) {
    error.value = `读取历史失败：${messageOf(exc)}`
  }
}

function fmtTime(value: string | null) {
  if (!value) return ''
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { hour12: false })
}

watch(
  () => props.symbol,
  () => {
    close()
    running.value = false
    nodes.value = []
    report.value = ''
    error.value = ''
    usage.value = null
    verdict.value = null
    consensus.value = null
    plan.value = null
    evidence.value = []
    memoryItems.value = []
    experienceItems.value = []
    asOf.value = ''
    reportTab.value = 'conclusion'
    previous.value = null
    void loadHistory()
  },
  { immediate: true },
)

onMounted(() => {
  void loadCalibration()
})

onBeforeUnmount(close)
</script>

<template>
  <section class="panel card">
    <div class="research-head">
      <div>
        <h3 style="margin: 0">深度模式</h3>
        <div class="sub-meta" style="margin-top: 4px">
          7 位分析师 → 多空辩论 → 交易员 → 风控三方审查，仅基于本地面板数据
        </div>
      </div>
      <div style="display: flex; align-items: center; gap: 10px">
        <select v-model.number="rounds" class="btn ghost" :disabled="running" style="padding: 6px">
          <option :value="1">1 轮辩论</option>
          <option :value="2">2 轮辩论</option>
          <option :value="3">3 轮辩论</option>
        </select>
        <button v-if="running" class="btn ghost" @click="cancel">取消</button>
        <button class="btn" :disabled="running || !symbol" @click="start">
          {{ running ? '推演中…' : '启动研究' }}
        </button>
      </div>
    </div>

    <div v-if="error" class="error-bar" style="margin-top: 10px">{{ error }}</div>

    <div v-if="nodes.length || stageText" class="agent-flow" style="margin-top: 12px">
      <div v-if="stageText" class="loading">{{ stageText }}</div>
      <div v-for="node in nodes" :key="node.node" class="agent-node">
        <span class="agent-dot" :class="node.status"></span>
        <span class="agent-label">{{ node.label }}</span>
        <span v-if="node.status === 'running'" class="sub-meta" style="margin: 0">进行中…</span>
        <span v-else-if="node.status === 'error'" class="agent-error">{{ node.message }}</span>
        <span v-else class="sub-meta agent-node-meta" style="margin: 0">
          <template v-if="node.durationMs">{{ (node.durationMs / 1000).toFixed(1) }}s</template>
          <template v-if="node.tokens"> · {{ node.tokens.toLocaleString('zh-CN') }} tokens</template>
          <template v-if="node.calls"> · {{ node.calls }} 次</template>
        </span>
      </div>
    </div>

    <div v-if="consensus || verdict" class="agent-decision-card">
      <div class="agent-decision-top">
        <span class="badge">决策摘要</span>
        <span class="sub-meta" style="margin: 0">数据日 {{ asOf || '—' }}</span>
        <span v-if="skillVersion" class="chip agent-skill" :title="'本次推演加载的技能版本'">
          {{ skillVersion }}
        </span>
      </div>
      <div class="agent-decision-grid">
        <div class="agent-decision-cell">
          <span class="agent-decision-k">研究结论</span>
          <strong>{{ consensus?.verdict || '—' }}</strong>
          <span class="agent-decision-note">
            倾向 {{ consensus?.leaning_score ?? '—' }} · 置信 {{ consensus?.confidence ?? '—' }}
          </span>
        </div>
        <div class="agent-decision-cell">
          <span class="agent-decision-k">风控裁定</span>
          <strong>{{ verdict?.decision || '—' }}</strong>
          <span class="agent-decision-note">
            最终上限 {{ verdict?.final_position_pct ?? '—' }}%
          </span>
        </div>
        <div class="agent-decision-cell">
          <span class="agent-decision-k">目标 / 止损</span>
          <strong>{{ priceText(plan?.target_price) }} / {{ priceText(plan?.stop_price) }}</strong>
          <span class="agent-decision-note">
            期望 {{ pctText(plan?.expected_return_pct) }} · 赔率
            {{ plan?.reward_risk !== undefined && plan?.reward_risk !== null ? Number(plan.reward_risk).toFixed(2) : '—' }}
          </span>
          <span class="agent-decision-note">
            风险预算 {{ plan?.risk_budget_pct ?? '—' }}% · 最大亏损 {{ plan?.max_loss_pct ?? '—' }}%
            <template v-if="plan?.risk_budget_ok === false">（超预算）</template>
            <template v-else-if="plan?.risk_budget_ok === true">（预算内）</template>
          </span>
        </div>
        <div class="agent-decision-cell">
          <span class="agent-decision-k">本次用量</span>
          <strong>{{ usage?.total_tokens ? usage.total_tokens.toLocaleString('zh-CN') + ' tokens' : '—' }}</strong>
          <span class="agent-decision-note">
            {{ usage?.calls ?? '—' }} 次调用 · {{ (durationMs / 1000).toFixed(1) }}s · #{{ runId ?? '—' }}
          </span>
        </div>
      </div>
      <div v-if="plan?.price_scenarios" class="agent-price-scenarios">
        <span class="agent-decision-k">多情景目标</span>
        <span>下行 {{ priceText(plan.price_scenarios.bear?.target) }}</span>
        <span>基准 {{ priceText(plan.price_scenarios.base?.target) }}</span>
        <span>上行 {{ priceText(plan.price_scenarios.bull?.target) }}</span>
      </div>
      <div v-if="positionAdvice.length" class="agent-position-advice">
        <div class="sub-meta" style="margin: 0 0 4px">
          分仓位建议（假设状态，不读取实际持仓）
        </div>
        <div v-for="row in positionAdvice" :key="row.key" class="agent-position-row">
          <strong>{{ row.label }}</strong>
          <span>{{ row.action }}</span>
          <span>目标 {{ row.target }}{{ row.target === '—' ? '' : '%' }}</span>
          <span class="sub-meta" style="margin: 0">{{ row.advice }}</span>
        </div>
      </div>
    </div>

    <details
      v-if="skillVersion || memoryItems.length || experienceItems.length"
      class="agent-context-panel"
    >
      <summary>
        本次上下文 ·
        技能 {{ skillVersion || '—' }} ·
        记忆 {{ memoryItems.length }} ·
        经验 {{ experienceItems.length }}
      </summary>
      <div class="agent-context-note">只读：只展示本次实际加载 / 注入的技能、记忆与经验，不读取实际持仓。</div>

      <div class="agent-context-section">
        <div class="agent-context-title">Skill</div>
        <div v-if="skillVersion" class="agent-context-skill">
          <strong>{{ skillVersion }}</strong>
          <span>仅追加到交易员 + 风控负责人的 system prompt</span>
        </div>
        <div v-else class="agent-context-empty">本次未加载技能。</div>
      </div>

      <div class="agent-context-section">
        <div class="agent-context-title">
          记忆 <span class="sub-meta" style="margin: 0">历史结论（不是事实）</span>
        </div>
        <div v-for="item in memoryItems" :key="`mem-${item.ref_id || item.title}`" class="agent-context-item">
          <div class="agent-context-meta">
            <span>{{ item.as_of || '—' }}</span>
            <span>{{ item.kind || '推演' }}</span>
            <span>事后：{{ item.outcome || '待验证' }}</span>
          </div>
          <div class="agent-context-body">
            <strong>{{ item.title || item.symbol || '历史结论' }}</strong>
            <span v-if="item.decision">{{ item.decision }}</span>
          </div>
        </div>
        <div v-if="!memoryItems.length" class="agent-context-empty">本次未命中同标的记忆。</div>
      </div>

      <div class="agent-context-section">
        <div class="agent-context-title">
          经验 <span class="sub-meta" style="margin: 0">经验（不是事实）</span>
        </div>
        <div v-for="item in experienceItems" :key="`exp-${item.id}`" class="agent-context-item">
          <div class="agent-context-meta">
            <span>{{ item.as_of || '—' }}</span>
            <span>{{ item.scope || '—' }} / {{ item.scope_key || '—' }}</span>
            <span>{{ item.evidence_count || 0 }} 次复盘</span>
            <span v-if="item.confidence !== undefined">置信 {{ item.confidence }}</span>
          </div>
          <div class="agent-context-body">
            <strong>{{ item.lesson || '经验卡' }}</strong>
            <span v-if="item.status">{{ item.status }}</span>
          </div>
        </div>
        <div v-if="!experienceItems.length" class="agent-context-empty">本次未命中经验卡。</div>
      </div>
    </details>

    <div v-if="diffRows.length && previous" class="agent-diff">
      <div class="agent-diff-title">与上次推演 #{{ previous.id }} 对比</div>
      <div v-for="row in diffRows" :key="row.label" class="agent-diff-row">
        <span class="agent-diff-label">{{ row.label }}</span>
        <span>{{ row.before }}</span>
        <span class="agent-diff-arrow">→</span>
        <span>{{ row.after }}</span>
      </div>
    </div>

    <template v-if="report">
      <div class="agent-report-tabs">
        <button
          v-for="group in REPORT_GROUPS"
          :key="group.key"
          type="button"
          class="chip"
          :class="{ active: reportTab === group.key }"
          @click="reportTab = group.key"
        >
          {{ group.label }}
        </button>
      </div>

      <div v-if="reportTab === 'data' && evidence.length" class="agent-evidence">
        <div class="agent-evidence-title">数据证据（点开看来源）</div>
        <details v-for="row in evidence" :key="`${row.label}-${row.source}`" class="agent-evidence-row">
          <summary>
            <strong>{{ row.label }}</strong>
            <span>{{ row.value }}</span>
          </summary>
          <div class="agent-evidence-source">{{ row.source }} · 截至 {{ row.as_of }}</div>
        </details>
      </div>

      <div class="markdown agent-report" v-html="render(visibleReport || '该部分暂无内容。')"></div>
    </template>

    <div v-if="!running && !report" class="loading" style="margin-top: 12px">
      {{
        symbol
          ? '点击「启动研究」，团队会读取面板数据并行推演。'
          : '先在自选、大盘或选股里打开一只标的。'
      }}
    </div>

    <details v-if="history.length" class="agent-history">
      <summary>历史推演（{{ history.length }}）</summary>
      <div v-for="item in history" :key="item.id" class="agent-history-row" @click="openRun(item.id)">
        <span>#{{ item.id }}</span>
        <span>{{ fmtTime(item.started_at) }}</span>
        <span>{{ item.status }}</span>
        <span v-if="item.verdict">
          {{ item.verdict.decision }} · {{ item.verdict.final_position_pct }}%
        </span>
      </div>
    </details>

    <details v-if="calibration?.roles.length" class="agent-calibration">
      <summary>角色置信度校准（近 {{ calibration.days }} 天）</summary>
      <div class="sub-meta" style="margin: 4px 0 6px">{{ calibration.note }}</div>
      <div class="agent-calibration-row head">
        <span>角色</span>
        <span>样本</span>
        <span>平均置信</span>
        <span>方向命中</span>
        <span>Brier</span>
      </div>
      <div v-for="row in calibration.roles" :key="row.role" class="agent-calibration-row">
        <span>{{ row.label }}</span>
        <span>{{ row.n }}</span>
        <span>{{ row.avg_confidence }}%</span>
        <span>{{ row.hit_rate }}%</span>
        <span>{{ row.brier }}</span>
        <span v-if="!row.reliable" class="sub-meta" style="margin: 0">样本少</span>
      </div>
    </details>
  </section>
</template>

<style scoped>
.agent-node-meta { color: var(--muted); font-size: 11px; }
.agent-decision-card {
  margin-top: 14px;
  padding: 14px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--bg-soft);
}
.agent-decision-top {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.agent-decision-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
  margin-top: 12px;
}
.agent-decision-cell {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}
.agent-decision-k { color: var(--muted); font-size: 11px; }
.agent-decision-cell strong { font-size: 20px; font-variant-numeric: tabular-nums; }
.agent-decision-note { color: var(--muted); font-size: 11px; line-height: 1.4; }
.agent-position-advice {
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px dashed var(--border-soft);
}
.agent-position-row {
  display: grid;
  grid-template-columns: 90px 60px 90px minmax(0, 1fr);
  gap: 8px;
  align-items: baseline;
  padding: 3px 0;
  font-size: 12px;
}
.agent-position-row strong { font-weight: 600; }
.agent-price-scenarios {
  display: flex;
  gap: 14px;
  flex-wrap: wrap;
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px dashed var(--border-soft);
  font-size: 12px;
}
.agent-price-scenarios span:nth-child(n + 2) { color: var(--muted); }
.agent-context-panel {
  margin-top: 10px;
  padding: 10px;
  border: 1px solid var(--border-soft);
  border-radius: 8px;
  background: var(--bg-soft);
  font-size: 12px;
}
.agent-context-panel summary { cursor: pointer; color: var(--muted); }
.agent-context-note { color: var(--muted); font-size: 11px; margin: 4px 0 8px; }
.agent-context-section { margin-top: 8px; }
.agent-context-title { display: flex; gap: 8px; align-items: baseline; margin-bottom: 4px; font-weight: 600; }
.agent-context-skill { display: flex; gap: 8px; align-items: baseline; }
.agent-context-skill span { color: var(--muted); }
.agent-context-item {
  padding: 5px 0;
  border-bottom: 1px dashed var(--border-soft);
}
.agent-context-item:last-child { border-bottom: 0; }
.agent-context-meta { display: flex; gap: 10px; flex-wrap: wrap; color: var(--muted); font-size: 11px; }
.agent-context-body { display: flex; gap: 8px; align-items: baseline; margin-top: 2px; line-height: 1.45; }
.agent-context-body strong { font-weight: 600; }
.agent-context-body span { color: var(--muted); }
.agent-context-empty { color: var(--muted); font-size: 11px; padding: 2px 0; }
.agent-diff {
  margin-top: 10px;
  padding: 10px;
  border: 1px solid var(--border-soft);
  border-radius: 8px;
  background: var(--bg-soft);
}
.agent-diff-title { font-size: 12px; color: var(--muted); margin-bottom: 4px; }
.agent-diff-row {
  display: grid;
  grid-template-columns: 80px 1fr 20px 1fr;
  gap: 8px;
  padding: 3px 0;
  font-size: 12px;
}
.agent-diff-label { color: var(--muted); }
.agent-diff-arrow { color: var(--muted); text-align: center; }
.agent-calibration { margin-top: 10px; font-size: 12px; }
.agent-calibration summary { cursor: pointer; color: var(--muted); }
.agent-calibration-row {
  display: grid;
  grid-template-columns: minmax(100px, 1.5fr) 50px 70px 80px 60px auto;
  gap: 8px;
  padding: 4px 0;
  border-bottom: 1px dashed var(--border-soft);
}
.agent-calibration-row.head { color: var(--muted); font-size: 11px; }
.agent-report-tabs {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 14px;
}
.agent-report-tabs .chip.active {
  border-color: var(--accent);
  color: var(--accent-text);
  background: var(--accent-soft);
}
.agent-evidence {
  margin-top: 10px;
  padding: 10px;
  border: 1px solid var(--border-soft);
  border-radius: 8px;
  background: var(--bg-soft);
}
.agent-evidence-title { color: var(--muted); font-size: 11px; margin-bottom: 4px; }
.agent-evidence-row {
  padding: 4px 0;
  border-bottom: 1px dashed var(--border-soft);
  font-size: 12px;
}
.agent-evidence-row:last-child { border-bottom: 0; }
.agent-evidence-row summary { cursor: pointer; display: flex; gap: 10px; justify-content: space-between; }
.agent-evidence-row summary strong { flex: 0 0 80px; }
.agent-evidence-source { color: var(--muted); font-size: 11px; margin: 4px 0 0 90px; }
.agent-report { margin-top: 8px; }
@media (max-width: 900px) {
  .agent-decision-grid { grid-template-columns: 1fr 1fr; }
  .agent-position-row { grid-template-columns: 80px 50px 80px minmax(0, 1fr); }
}
@media (max-width: 600px) {
  .agent-decision-grid { grid-template-columns: 1fr; }
}
</style>
