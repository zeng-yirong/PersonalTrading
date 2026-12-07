<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { api } from '../api'
import type {
  OverallGate,
  OverallReport,
  OverallReportSummary,
  OverallScan,
  OverallSummaryOverall,
  OverallSummarySection,
  OverallTheme,
} from '../types'

const scan = ref<OverallScan | null>(null)
const report = ref<OverallReport | null>(null)
const gate = ref<OverallGate | null>(null)
const gateHistory = ref<OverallGate[]>([])
const history = ref<OverallReportSummary[]>([])
const loading = ref(false)
const error = ref('')
const stage = ref('')
const stageKey = ref('')
const resultHead = ref<HTMLElement | null>(null)
let source: EventSource | null = null

const themes = computed<OverallTheme[]>(() => {
  if (report.value) return report.value.themes
  const scanValue = scan.value
  if (!scanValue) return []
  const score = Number(gate.value?.score || 0)
  const sentimentScore = Number(scanValue.sentiment?.percentile ?? scanValue.sentiment?.score ?? 50)
  return [
    {
      id: 'market:market',
      kind: 'market',
      name: '大盘',
      score,
      rating: ratingOf(score),
      stage: gate.value?.status === 'open' ? '进攻' : '震荡',
      now: `闸门 ${gate.value?.status || '—'}，${score} 分`,
    },
    {
      id: 'sentiment:sentiment',
      kind: 'sentiment',
      name: '情绪',
      score: sentimentScore,
      rating: ratingOf(sentimentScore),
      stage: scanValue.sentiment?.stage,
      now: `情绪分 ${scanValue.sentiment?.score ?? '—'}，分位 ${scanValue.sentiment?.percentile ?? '—'}`,
    },
    ...(scanValue.styles || []),
    ...(scanValue.industries || []),
  ]
})
const gateLabel = computed(() => {
  if (!gate.value) return '未计算'
  return { open: '开放', selective: '选择性开放', closed: '关闭' }[gate.value.status]
})
const gateClass = computed(() => gate.value?.status || 'closed')
const pipelineSteps = [
  { key: 'scan', label: '扫描' },
  { key: 'gate', label: '闸门' },
  { key: 'agents', label: '4 领域' },
  { key: 'risk', label: '风险' },
  { key: 'strategist', label: '配置' },
  { key: 'validate', label: '校验' },
  { key: 'save', label: '保存' },
]
const stageIndex = computed(() =>
  pipelineSteps.findIndex((step) => step.key === stageKey.value),
)
const domainAgents = computed(() =>
  (report.value?.agents || []).filter((agent) =>
    ['market', 'sentiment', 'industry', 'style'].includes(agent.role),
  ),
)
const otherAgents = computed(() =>
  (report.value?.agents || []).filter((agent) =>
    ['risk', 'strategist'].includes(agent.role),
  ),
)
const allowedIds = computed(
  () => new Set((gate.value?.allowed || []).map((item) => item.id)),
)
const kindFilter = ref('all')
const ratingFilter = ref('all')
const displayThemes = computed(() =>
  (report.value?.themes || []).filter(
    (theme) =>
      (kindFilter.value === 'all' || theme.kind === kindFilter.value) &&
      (ratingFilter.value === 'all' || theme.rating === ratingFilter.value),
  ),
)
const scenarioTotal = computed(() =>
  Object.values(report.value?.scenarios || {}).reduce(
    (sum, item) => sum + Number(item?.probability || 0),
    0,
  ),
)
const summarySections = computed<OverallSummarySection[]>(() => {
  const current = report.value
  if (!current) return []
  const fill = (section: OverallSummarySection): OverallSummarySection => {
    const themed = (current.themes || []).filter((theme) => theme.kind === section.role)
    const theme =
      section.role === 'style'
        ? [...themed].sort((a, b) => Number(b.score) - Number(a.score))[0]
        : themed.find((item) => item.id === `${section.role}:${section.role}`) || themed[0]
    const qualitative = section.qualitative || section.stance || theme?.stage || '—'
    return {
      ...section,
      stage: section.stage || theme?.stage || '—',
      rating: section.rating || theme?.rating || '—',
      qualitative,
      text: section.text.includes('评分与主题结论见下表')
        ? `${qualitative}。`
        : conciseSummary(section.text),
    }
  }
  if (current.summary_sections?.length) return current.summary_sections.map(fill)
  const labels: Record<string, string> = {
    market: '大盘',
    sentiment: '情绪',
    style: '风格',
  }
  const fromAgents = (current.agents || [])
    .filter((agent) => labels[agent.role])
    .map((agent) =>
      fill({
        role: agent.role,
        label: labels[agent.role],
        stance: agent.stance || '',
        confidence: agent.confidence,
        text: conciseSummary(agent.summary),
      }),
    )
  if (fromAgents.length) return fromAgents
  return [
    fill({
      role: 'market',
      label: '研究结论',
      stance: current.regime.label,
      confidence: current.regime.score,
      text: conciseSummary(current.regime.summary),
    }),
  ]
})
const summaryOverall = computed<OverallSummaryOverall>(() => {
  const current = report.value
  if (current?.summary_overall) return current.summary_overall
  const marketTheme =
    current?.themes.find((theme) => theme.id === 'market:market') ||
    current?.themes.find((theme) => theme.kind === 'market')
  const marketAgent = current?.agents?.find((agent) => agent.role === 'market')
  const gateScore = Number(gate.value?.score || 0)
  return {
    stage: marketTheme?.stage || current?.regime.label || '—',
    qualitative: marketAgent?.stance || current?.regime.label || '—',
    rating: marketTheme?.rating || ratingOf(gateScore),
  }
})
const reportGapGroups = computed(() => groupGaps(report.value?.data_gaps || []))
const scanGapGroups = computed(() => groupGaps(scan.value?.data_gaps || []))

function closeSource() {
  if (source) {
    source.close()
    source = null
  }
}

function messageOf(exc: unknown) {
  return exc instanceof Error ? exc.message : String(exc)
}

function normalizeReport(input: any): OverallReport {
  if (input?.report && !input.themes) {
    return {
      ...input.report,
      id: input.id,
      as_of: input.as_of,
      model: input.model,
      markdown: input.markdown,
      snapshot: input.snapshot,
      snapshot_digest: input.snapshot_digest,
      number_audit: input.number_audit,
      prompt_tokens: input.prompt_tokens,
      completion_tokens: input.completion_tokens,
      gate_id: input.gate_id,
      created_at: input.created_at,
    }
  }
  return input as OverallReport
}

function formatScore(score: number) {
  return Number.isFinite(score) ? score.toFixed(1) : '—'
}

function ratingOf(score: number) {
  if (score >= 70) return '超配'
  if (score >= 50) return '标配'
  if (score >= 35) return '低配'
  return '回避'
}

function summaryLabel(role: string, fallback: string) {
  return (
    { market: '当前大盘状态', sentiment: '情绪阶段', style: '当前风格' }[role] ||
    fallback
  )
}

function groupGaps(raw: string[]) {
  const seen = new Set<string>()
  const groups = [
    { label: '数据源', items: [] as string[] },
    { label: '角色自述', items: [] as string[] },
    { label: '生成/调用', items: [] as string[] },
  ]
  for (const value of raw) {
    const text = String(value || '').trim()
    const key = text.replace(/\s+/g, '').toLowerCase()
    if (!text || seen.has(key)) continue
    seen.add(key)
    const target = /角色调用失败|调用失败/.test(text)
      ? groups[2]
      : /未提供|没有提供|缺少|未给出/.test(text)
        ? groups[1]
        : groups[0]
    target.items.push(text)
  }
  return groups.filter((group) => group.items.length)
}

function conciseSummary(raw: string) {
  const text = String(raw || '').trim()
  if (!text) return '暂无结论摘要。'
  const known = [
    '闸门', 'open', 'closed', 'score', '仓位上限', 'expires_at',
    '上涨占比', '涨停', '跌停', '成交额', '融资余额', '两融',
    'MA20', 'MA60', '站上', '净流入', '净流出',
  ]
  const sentences = text.split(/(?<=[。；])/).map((item) => item.trim()).filter(Boolean)
  const kept = sentences.filter((sentence) => {
    const numbers = sentence.match(/\d+(?:\.\d+)?/g) || []
    return !(known.some((token) => sentence.includes(token)) && numbers.length >= 2)
  })
  const result = (kept.length ? kept : sentences).slice(0, 1).join('')
  return result.length > 90 ? `${result.slice(0, 88).replace(/[，；、]$/, '')}…` : result
}

function isExecutable(themeId: string) {
  return gate.value?.status !== 'closed' && allowedIds.value.has(themeId)
}

function themeName(id: string) {
  return themes.value.find((item) => item.id === id)?.name || id
}

function pct(value: unknown, digits = 2) {
  const number = Number(value)
  return Number.isFinite(number) ? `${number > 0 ? '+' : ''}${number.toFixed(digits)}%` : '—'
}

function fmtTime(value: string | undefined) {
  if (!value) return ''
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { hour12: false })
}

async function loadContext() {
  error.value = ''
  try {
    const data = await api.overallContext()
    scan.value = data
    gate.value = data.gate || (await api.overallGate(false))
  } catch (exc) {
    error.value = `读取整体扫描失败：${messageOf(exc)}`
  }
}

async function loadGateHistory() {
  try {
    const data = await api.overallGateHistory(5, true)
    gateHistory.value = data.gates || []
  } catch {
    gateHistory.value = []
  }
}

async function loadHistory() {  try {
    const data = await api.overallReports(10)
    history.value = data.reports
  } catch {
    /* history is optional */
  }
}

async function openReport(id: number) {
  if (loading.value) return
  error.value = ''
  try {
    report.value = normalizeReport(await api.overallReport(id))
    gate.value = report.value.gate
    if (report.value.snapshot) scan.value = report.value.snapshot
    await nextTick()
    resultHead.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  } catch (exc) {
    error.value = `读取整体报告失败：${messageOf(exc)}`
  }
}

function cancel() {
  closeSource()
  loading.value = false
  stage.value = ''
  stageKey.value = ''
  error.value = '已取消本次整体研究。'
}

function generate() {
  if (loading.value) return
  closeSource()
  loading.value = true
  error.value = ''
  stage.value = '连接研究服务…'
  stageKey.value = 'scan'
  const force = Boolean(report.value)
  let stream: EventSource
  try {
    stream = new EventSource(api.overallStreamUrl(force))
  } catch (exc) {
    loading.value = false
    error.value = `无法建立流式连接：${messageOf(exc)}`
    return
  }
  source = stream
  let finished = false

  stream.addEventListener('stage', (raw) => {
    try {
      const event = JSON.parse((raw as MessageEvent).data) as { message?: string; stage?: string }
      if (event.message) stage.value = event.message
      if (event.stage) stageKey.value = event.stage
    } catch {
      /* ignore */
    }
  })

  stream.addEventListener('done', (raw) => {
    finished = true
    loading.value = false
    stage.value = ''
    stageKey.value = ''
    closeSource()
    try {
      const event = JSON.parse((raw as MessageEvent).data) as { result?: OverallReport }
      if (event.result) {
        report.value = normalizeReport(event.result)
        gate.value = report.value.gate
        if (report.value.snapshot) scan.value = report.value.snapshot
        void loadHistory()
        void nextTick().then(() =>
          resultHead.value?.scrollIntoView({ behavior: 'smooth', block: 'start' }),
        )
      } else {
        error.value = '整体研究完成但没有返回报告。'
      }
    } catch (exc) {
      error.value = `整体报告解析失败：${messageOf(exc)}`
    }
  })

  stream.addEventListener('error', (raw) => {
    if (finished) return
    const data = (raw as MessageEvent).data
    if (data) {
      try {
        error.value = (JSON.parse(data) as { message?: string }).message || '整体研究失败'
      } catch {
        error.value = '整体研究失败'
      }
    } else if (loading.value) {
      error.value = '连接中断：请确认后端在运行。'
    }
    loading.value = false
    stage.value = ''
    stageKey.value = ''
    closeSource()
  })
}

onMounted(() => {
  void loadContext()
  void loadHistory()
  void loadGateHistory()
})

onBeforeUnmount(closeSource)
</script>

<template>
  <section class="overall-panel">
    <div class="overall-head">
      <div>
        <h3 style="margin: 0">整体研究</h3>
      </div>
      <div class="overall-actions">
        <button class="btn ghost" :disabled="loading" @click="loadContext">刷新扫描</button>
        <button v-if="loading" class="btn ghost" @click="cancel">取消</button>
        <button class="btn" :disabled="loading || !scan" @click="generate">
          {{ loading ? '研究中…' : report ? '重新生成' : '生成整体报告' }}
        </button>
      </div>
    </div>

    <div v-if="error" class="error-bar" style="margin-top: 10px">{{ error }}</div>
    <div v-if="loading" class="overall-progress">
      <div class="overall-steps">
        <span
          v-for="(step, index) in pipelineSteps"
          :key="step.key"
          class="overall-step"
          :class="{ done: index < stageIndex, current: index === stageIndex }"
        >
          {{ step.label }}
        </span>
      </div>
      <div>{{ stage || '扫描与多智能体分析中…' }}</div>
    </div>

    <div v-if="gate" class="overall-gate" :class="`gate-${gateClass}`">
      <div class="overall-gate-main">
        <span class="overall-gate-status">{{ gateLabel }}</span>
        <strong>{{ gate.score }} 分</strong>
        <span>仓位上限由市场预算决定</span>
        <span class="sub-meta" style="margin: 0">有效期至 {{ gate.expires_at || '下一交易日' }}</span>
        <span v-if="gate.stale" class="badge down">已过期 → 按关闭</span>
      </div>
      <div class="overall-gate-reasons">
        <span v-for="reason in gate.reasons.slice(0, 4)" :key="reason">{{ reason }}</span>
      </div>
      <div v-if="gate.allowed?.length" class="overall-allow">
        白名单：
        <span v-for="item in gate.allowed" :key="item.id" class="chip">{{ item.key }}</span>
      </div>
      <div v-else class="sub-meta" style="margin: 4px 0 0">
        白名单为空：只研究，不允许新开多头；卖出/止损不受影响。
      </div>
    </div>

    <details v-if="gateHistory.length" class="overall-gate-history">
      <summary>闸门复盘（最近 {{ gateHistory.length }} 次）</summary>
      <table>
        <thead>
          <tr><th>日期</th><th>状态</th><th>T+5</th><th>T+20</th><th>误开</th><th>误关</th></tr>
        </thead>
        <tbody>
          <tr v-for="item in gateHistory" :key="item.id || item.as_of">
            <td>{{ item.as_of }}</td>
            <td>{{ item.status }}</td>
            <td>{{ item.review?.t5_return == null ? '待验证' : item.review.t5_return + '%' }}</td>
            <td>{{ item.review?.t20_return == null ? '待验证' : item.review.t20_return + '%' }}</td>
            <td>{{ item.review?.false_open ? '是' : '—' }}</td>
            <td>{{ item.review?.false_closed ? '是' : '—' }}</td>
          </tr>
        </tbody>
      </table>
      <p class="sub-meta">只展示，不自动改阈值；样本 &lt;20 不下结论。</p>
    </details>

    <template v-if="report">
      <div ref="resultHead" class="overall-report-head">
        <span class="badge">截至 {{ report.as_of }}</span>
        <span
          v-if="report.snapshot_digest"
          class="badge mono"
          title="报告生成时的面板快照指纹，用于审计"
        >面板 {{ report.snapshot_digest }}</span>
        <span v-if="report.industry_basis === 'sw_l1_net_flow'" class="badge">SW1 当日净流</span>
        <span v-else class="badge">历史口径</span>
        <span v-if="report.cached" class="badge">同快照缓存</span>
        <span v-if="report.number_audit" class="badge" :class="report.number_audit.ok ? 'up' : 'down'">
          数字核对 {{ Math.round(report.number_audit.ratio * 100) }}%
        </span>
      </div>

      <div class="overall-summary-card">
        <div class="overall-summary-head">
          <strong>研究结论</strong>
        </div>
        <div class="overall-summary-meta overall-summary-meta-global">
          <span>阶段：{{ summaryOverall.stage }}</span>
          <span>定性：{{ summaryOverall.qualitative }}</span>
          <span>评级：{{ summaryOverall.rating }}</span>
        </div>
        <div class="overall-summary-grid">
          <div
            v-for="section in summarySections"
            :key="section.role"
            class="overall-summary-section"
            :class="`summary-${section.role}`"
          >
            <div class="overall-summary-section-head">
              <strong>{{ summaryLabel(section.role, section.label) }}</strong>
              <span v-if="section.confidence !== null && section.confidence !== undefined" class="sub-meta" style="margin: 0">
                信心 {{ section.confidence }}
              </span>
            </div>
            <p>{{ section.text }}</p>
          </div>
        </div>
      </div>

      <div class="overall-table-toolbar">
        <span class="sub-meta" style="margin: 0">
          显示 {{ displayThemes.length }} / {{ report.themes.length }} 行
        </span>
        <select v-model="kindFilter" aria-label="按类型筛选">
          <option value="all">全部类型</option>
          <option value="market">大盘</option>
          <option value="sentiment">情绪</option>
          <option value="style">风格</option>
          <option value="industry">行业</option>
        </select>
        <select v-model="ratingFilter" aria-label="按评级筛选">
          <option value="all">全部评级</option>
          <option value="超配">超配</option>
          <option value="标配">标配</option>
          <option value="低配">低配</option>
          <option value="回避">回避</option>
        </select>
      </div>

      <div class="overall-table-wrap">
        <table class="overall-table">
          <thead>
            <tr>
              <th>主题</th><th>类型</th><th>评分</th><th>评级</th><th>阶段</th><th>执行</th>
              <th>现在</th><th>买入条件</th><th>回避条件</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="theme in displayThemes" :key="theme.id">
              <td>
                <strong>{{ theme.name }}</strong>
              </td>
              <td>{{ theme.kind }}</td>
              <td>
                <div class="overall-score-cell">
                  <span>{{ formatScore(theme.score) }}</span>
                  <span class="overall-score-track">
                    <i :style="{ width: `${Math.max(0, Math.min(100, Number(theme.score) || 0))}%` }"></i>
                  </span>
                </div>
              </td>
              <td><span class="overall-rating" :class="`rating-${theme.rating}`">{{ theme.rating }}</span></td>
              <td>{{ theme.stage || '—' }}</td>
              <td>
                <span v-if="isExecutable(theme.id)" class="overall-exec on">可执行</span>
                <span v-else-if="gate?.status === 'closed'" class="overall-exec off">闸门关闭</span>
                <span v-else class="overall-exec research">仅研究</span>
              </td>
              <td>{{ theme.now || '—' }}</td>
              <td>{{ theme.entry || '—' }}</td>
              <td>{{ theme.avoid || '—' }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div class="overall-two-col">
        <div class="overall-card">
          <h4>建议入手</h4>
          <div v-for="item in report.buy" :key="item.theme_id" class="overall-line">
            <strong>{{ themeName(item.theme_id) }}</strong>
            <span>优先级 {{ item.priority }}</span>
            <span>{{ item.conditions }}</span>
            <span class="sub-meta" style="margin: 0">{{ item.position_range }}</span>
          </div>
          <div v-if="!report.buy?.length" class="sub-meta" style="margin: 0">
            闸门未放行，本次不给新的买入方向。
          </div>
        </div>
        <div class="overall-card">
          <h4>建议回避</h4>
          <div v-for="item in report.avoid" :key="item.theme_id" class="overall-line">
            <strong>{{ themeName(item.theme_id) }}</strong>
            <span>{{ item.reason }}</span>
            <span class="sub-meta" style="margin: 0">触发：{{ item.trigger }}</span>
          </div>
        </div>
      </div>

      <div class="overall-two-col">
        <div class="overall-card">
          <h4>未来情景</h4>
          <div v-for="(item, key) in report.scenarios" :key="key" class="overall-line">
            <strong>{{ key === 'base' ? '基准' : key === 'bull' ? '乐观' : '悲观' }} {{ item.probability }}%</strong>
            <span>{{ item.path }}</span>
            <span v-if="item.triggers?.length" class="sub-meta" style="margin: 0">
              触发：{{ item.triggers.join('、') }}
            </span>
          </div>
          <div class="sub-meta" style="margin: 6px 0 0">概率合计 {{ scenarioTotal }}%</div>
        </div>
        <div class="overall-card">
          <h4>观察信号</h4>
          <div v-for="(item, index) in report.watching" :key="index" class="overall-line">
            <span class="badge">{{ item.kind }}</span>
            <span>{{ item.text }}</span>
            <span class="sub-meta" style="margin: 0">{{ item.metric }} {{ item.op }} {{ item.value }}</span>
          </div>
          <div v-if="!report.watching?.length" class="sub-meta" style="margin: 0">未生成结构化观察信号。</div>
        </div>
      </div>

      <details class="overall-agents">
        <summary>
          多智能体 · 4 个领域角色卡
          <span class="sub-meta" style="margin: 0">
            大盘 / 情绪 / 行业 / 风格并行 → 风险审查 → 配置经理 → finalizer（点击展开）
          </span>
        </summary>
        <div class="overall-pipeline">
          <span>大盘 / 情绪 / 行业 / 风格 4 个领域分析师并行</span>
          <span class="overall-pipe-arrow">→</span>
          <span>风险审查（只能降级）</span>
          <span class="overall-pipe-arrow">→</span>
          <span>配置经理（只引用 13 个 id）</span>
          <span class="overall-pipe-arrow">→</span>
          <span>确定性 finalizer</span>
        </div>
        <div v-if="domainAgents.length" class="overall-agent-grid">
          <div v-for="agent in domainAgents" :key="agent.role" class="overall-agent-card">
            <div class="overall-agent-top">
              <strong>{{ agent.label }}</strong>
              <span class="badge" :class="agent.status === 'failed' ? 'down' : 'up'">
                {{ agent.status === 'failed' ? '失败' : '完成' }}
              </span>
            </div>
            <div class="overall-agent-meta">
              <span v-if="agent.stance">{{ agent.stance }}</span>
              <span v-if="agent.confidence !== null && agent.confidence !== undefined">
                信心 {{ agent.confidence }}
              </span>
              <span v-if="agent.theme_count">{{ agent.theme_count }} 个主题</span>
            </div>
            <p>{{ agent.summary }}</p>
            <span v-if="agent.error" class="overall-agent-error">{{ agent.error }}</span>
          </div>
        </div>
        <div v-else class="sub-meta" style="margin: 6px 0 0">
          历史报告生成时未记录角色明细；点「重新生成」可看到 4 个领域角色卡。
        </div>
        <div v-if="otherAgents.length" class="overall-agent-extra">
          <div v-for="agent in otherAgents" :key="agent.role" class="overall-agent-extra-row">
            <strong>{{ agent.label }}</strong>
            <span>{{ agent.summary }}</span>
            <span v-if="agent.error" class="overall-agent-error">{{ agent.error }}</span>
          </div>
        </div>
      </details>

      <details v-if="report.data_gaps?.length" class="overall-gaps">
        <summary>数据缺口（{{ report.data_gaps.length }} 条，点击展开）</summary>
        <div v-for="group in reportGapGroups" :key="group.label" class="overall-gap-group">
          <strong>{{ group.label }}（{{ group.items.length }}）</strong>
          <ul>
            <li v-for="gap in group.items" :key="gap">{{ gap }}</li>
          </ul>
        </div>
      </details>
    </template>

    <template v-else-if="scan">
      <div class="overall-scan-title">扫描预览（未调用模型）</div>
      <div class="overall-table-wrap">
        <table class="overall-table">
          <thead>
            <tr>
              <th>主题</th><th>类型</th><th>评分</th>
              <th class="overall-th-help">
                评级
                <span
                  class="overall-help"
                  tabindex="0"
                  role="note"
                  aria-label="评级说明"
                  title="评级：超配≥70、标配50–69、低配35–49、回避<35。扫描预览里的评级只由确定性指标计算，尚未经过领域角色与风险审查。"
                >!</span>
              </th>
              <th class="overall-th-help">
                关键指标
                <span
                  class="overall-help"
                  tabindex="0"
                  role="note"
                  aria-label="关键指标说明"
                  title="扫描阶段不调用模型：资金=申万一级当日净流入/出（亿元，正为流入、负为流出）；20日=区间收益；其他字段来自对应数据块。"
                >!</span>
              </th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="theme in themes" :key="theme.id">
              <td><strong>{{ theme.name }}</strong></td>
              <td>{{ theme.kind }}</td>
              <td>{{ formatScore(theme.score) }}</td>
              <td><span class="overall-rating" :class="`rating-${theme.rating}`">{{ theme.rating }}</span></td>
              <td>
                <span v-if="theme.net_flow_yi !== undefined">资金 {{ theme.net_flow_yi > 0 ? '+' : '' }}{{ theme.net_flow_yi }} 亿｜</span>
                <span v-if="theme.ret20 !== undefined">20日 {{ pct(theme.ret20) }}｜</span>
                <span v-if="theme.limit_up_n !== undefined">涨停 {{ theme.limit_up_n }}｜</span>
                <span v-if="theme.stocks !== undefined">{{ theme.stocks }} 只</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <details v-if="scan.data_gaps?.length" class="overall-gaps">
        <summary>数据缺口（{{ scan.data_gaps.length }} 条，点击展开）</summary>
        <div v-for="group in scanGapGroups" :key="group.label" class="overall-gap-group">
          <strong>{{ group.label }}（{{ group.items.length }}）</strong>
          <ul>
            <li v-for="gap in group.items" :key="gap">{{ gap }}</li>
          </ul>
        </div>
      </details>
    </template>

    <div v-if="history.length" class="overall-history">
      <div class="overall-history-head">
        <strong>历史整体报告</strong>
        <span class="sub-meta" style="margin: 0">点击载入</span>
      </div>
      <button
        v-for="item in history"
        :key="item.id"
        type="button"
        class="overall-history-row"
        @click="openReport(item.id)"
      >
        <span class="mono">#{{ item.id }}</span>
        <span>{{ item.as_of }}</span>
        <span>{{ item.regime }}</span>
        <span class="sub-meta" style="margin: 0">{{ fmtTime(item.created_at) }}</span>
      </button>
    </div>
  </section>
</template>

<style scoped>
.overall-panel { margin-top: 4px; }
.overall-head {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  align-items: flex-start;
  flex-wrap: wrap;
}
.overall-actions { display: flex; gap: 8px; flex-wrap: wrap; }
.overall-progress {
  margin-top: 10px;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--accent-soft);
  color: var(--accent-text);
  font-size: 12px;
}
.overall-steps {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  margin-bottom: 5px;
}
.overall-step {
  padding: 1px 7px;
  border: 1px solid var(--border);
  border-radius: 999px;
  color: var(--muted);
  font-size: 10px;
}
.overall-step.done { border-color: var(--accent); color: var(--accent-text); }
.overall-step.current { border-color: var(--accent); background: var(--accent); color: #fff; }
.overall-pipeline {
  display: flex;
  gap: 7px;
  align-items: baseline;
  flex-wrap: wrap;
  margin-top: 10px;
  padding: 8px 10px;
  border: 1px dashed var(--border);
  border-radius: 8px;
  font-size: 11px;
  color: var(--muted);
}
.overall-pipeline strong { color: var(--text); font-size: 12px; }
.overall-pipe-arrow { color: var(--accent-text); }
.overall-gate {
  margin-top: 12px;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-left: 4px solid var(--muted);
  border-radius: 10px;
  background: var(--bg-soft);
}
.overall-gate.gate-open { border-left-color: var(--up, #16a34a); }
.overall-gate.gate-selective { border-left-color: #d97706; }
.overall-gate.gate-closed { border-left-color: var(--down, #dc2626); }
.overall-gate-main {
  display: flex;
  gap: 10px;
  align-items: baseline;
  flex-wrap: wrap;
  font-size: 12px;
}
.overall-gate-status {
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--panel-2);
  font-weight: 700;
}
.overall-gate-reasons {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 4px;
  color: var(--muted);
  font-size: 11px;
}
.overall-allow {
  margin-top: 6px;
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  align-items: baseline;
  font-size: 11px;
}
.overall-gate-history {
  margin-top: 8px;
  font-size: 12px;
}
.overall-gate-history summary { cursor: pointer; color: var(--muted); }
.overall-gate-history table { margin-top: 6px; border-collapse: collapse; }
.overall-gate-history th,
.overall-gate-history td {
  padding: 2px 12px;
  border-bottom: 1px solid var(--border-soft);
  text-align: left;
}
.overall-report-head {
  display: flex;
  gap: 8px;
  align-items: baseline;
  flex-wrap: wrap;
  margin-top: 14px;
}
.overall-scan-title {
  margin: 14px 0 6px;
  color: var(--muted);
  font-size: 12px;
}
.overall-agents {
  margin-top: 8px;
  padding: 10px;
  border: 1px solid var(--border-soft);
  border-radius: 8px;
  background: var(--bg-soft);
}
.overall-agents > summary,
.overall-gaps > summary {
  cursor: pointer;
  font-size: 12px;
  font-weight: 600;
}
.overall-agents > summary .sub-meta,
.overall-gaps > summary .sub-meta {
  font-weight: 400;
  margin-left: 6px;
}
.overall-agents-head {
  display: flex;
  gap: 10px;
  align-items: baseline;
  flex-wrap: wrap;
  margin-bottom: 6px;
}
.overall-agent-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
}
.overall-agent-card {
  padding: 8px;
  border: 1px solid var(--border-soft);
  border-radius: 7px;
  background: var(--panel);
}
.overall-agent-top {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  align-items: baseline;
  font-size: 12px;
}
.overall-agent-meta {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 3px;
  color: var(--muted);
  font-size: 10px;
}
.overall-agent-card p {
  margin: 4px 0 0;
  color: var(--muted);
  font-size: 11px;
  line-height: 1.5;
}
.overall-agent-error { color: var(--down, #dc2626); font-size: 10px; }
.overall-agent-extra {
  margin-top: 8px;
  padding-top: 6px;
  border-top: 1px dashed var(--border-soft);
}
.overall-agent-extra-row {
  display: flex;
  gap: 8px;
  align-items: baseline;
  flex-wrap: wrap;
  padding: 3px 0;
  font-size: 11px;
}
.overall-summary-card {
  margin: 8px 0 10px;
  padding: 10px;
  border: 1px solid var(--border-soft);
  border-radius: 8px;
  background: var(--bg-soft);
}
.overall-summary-head {
  display: flex;
  gap: 8px;
  align-items: baseline;
  flex-wrap: wrap;
  margin-bottom: 6px;
}
.overall-summary-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
}
.overall-summary-section {
  padding: 8px;
  border: 1px solid var(--border-soft);
  border-left: 3px solid var(--accent);
  border-radius: 7px;
  background: var(--panel);
}
.overall-summary-section.summary-market { border-left-color: #2563eb; }
.overall-summary-section.summary-sentiment { border-left-color: #d97706; }
.overall-summary-section.summary-style { border-left-color: #16a34a; }
.overall-summary-section-head {
  display: flex;
  gap: 6px;
  align-items: baseline;
  flex-wrap: wrap;
  font-size: 12px;
}
.overall-summary-section p {
  margin: 5px 0 0;
  color: var(--muted);
  font-size: 11px;
  line-height: 1.55;
}
.overall-summary-meta {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 5px;
  color: var(--text);
  font-size: 11px;
}
.overall-summary-meta span {
  padding: 1px 6px;
  border: 1px solid var(--border-soft);
  border-radius: 999px;
  background: var(--bg-soft);
}
.overall-summary-meta span:nth-child(2) { color: var(--accent-text); }
.overall-summary-meta-global { margin: 4px 0 9px; }
@media (max-width: 900px) {
  .overall-summary-grid { grid-template-columns: 1fr; }
}
.overall-table-wrap {
  margin-top: 10px;
  overflow: auto;
  border: 1px solid var(--border-soft);
  border-radius: 8px;
}
.overall-table-toolbar {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
  margin-top: 10px;
}
.overall-table-toolbar select {
  padding: 4px 7px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--bg-soft);
  color: var(--text);
  font: inherit;
  font-size: 11px;
}
.overall-score-cell {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 72px;
}
.overall-score-track {
  width: 42px;
  height: 4px;
  overflow: hidden;
  border-radius: 999px;
  background: var(--border-soft);
}
.overall-score-track i {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--accent);
}
.overall-exec {
  padding: 1px 6px;
  border-radius: 999px;
  font-size: 10px;
  white-space: nowrap;
}
.overall-exec.on { color: var(--up, #16a34a); background: rgba(22, 163, 74, 0.1); }
.overall-exec.off { color: var(--down, #dc2626); background: rgba(220, 38, 38, 0.1); }
.overall-exec.research { color: var(--muted); background: var(--bg-soft); }
.overall-flow-note {
  margin-top: 2px;
  color: var(--muted);
  font-size: 10px;
  white-space: nowrap;
}
.overall-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 11px;
}
.overall-table th,
.overall-table td {
  padding: 6px 8px;
  border-bottom: 1px solid var(--border-soft);
  text-align: left;
  vertical-align: top;
}
.overall-table th {
  position: sticky;
  top: 0;
  background: var(--panel-2);
  color: var(--muted);
  font-weight: 600;
  white-space: nowrap;
}
.overall-th-help { padding-right: 8px !important; }
.overall-help {
  position: static;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 12px;
  height: 12px;
  margin-left: 5px;
  vertical-align: 1px;
  border: 1px solid var(--border);
  border-radius: 50%;
  color: var(--accent-text);
  font-size: 9px;
  line-height: 1;
  cursor: help;
}
.overall-help:focus { outline: 2px solid var(--accent); outline-offset: 1px; }
.overall-table td { max-width: 220px; }
.overall-table th:first-child,
.overall-table td:first-child {
  position: sticky;
  left: 0;
  z-index: 1;
  background: var(--panel);
}
.overall-table th:first-child { z-index: 2; background: var(--panel-2); }
.overall-rating {
  padding: 1px 6px;
  border-radius: 999px;
  border: 1px solid var(--border);
  white-space: nowrap;
}
.overall-rating.rating-超配 { color: var(--up, #16a34a); border-color: currentColor; }
.overall-rating.rating-回避 { color: var(--down, #dc2626); border-color: currentColor; }
.overall-two-col {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
  margin-top: 10px;
}
.overall-card {
  padding: 10px;
  border: 1px solid var(--border-soft);
  border-radius: 8px;
  background: var(--bg-soft);
}
.overall-card h4 { margin: 0 0 6px; font-size: 12px; }
.overall-line {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  align-items: baseline;
  padding: 4px 0;
  border-bottom: 1px dashed var(--border-soft);
  font-size: 12px;
}
.overall-line:last-child { border-bottom: 0; }
.overall-gaps {
  margin-top: 10px;
  padding: 10px;
  border: 1px solid var(--border-soft);
  border-radius: 8px;
  color: var(--muted);
  font-size: 12px;
}
.overall-gaps ul { margin: 4px 0 0; padding-left: 18px; }
.overall-gap-group { margin-top: 6px; }
.overall-gap-group strong { font-size: 11px; }
.overall-history { margin-top: 14px; border-top: 1px solid var(--border-soft); padding-top: 10px; }
.overall-history-head { display: flex; gap: 10px; align-items: baseline; margin-bottom: 4px; }
.overall-history-row {
  display: grid;
  grid-template-columns: 50px 90px 90px 1fr;
  gap: 10px;
  width: 100%;
  padding: 6px 4px;
  border: 0;
  border-bottom: 1px solid var(--border-soft);
  background: transparent;
  color: inherit;
  font: inherit;
  font-size: 11px;
  text-align: left;
  cursor: pointer;
}
.overall-history-row:hover { background: var(--accent-soft); }
@media (max-width: 900px) {
  .overall-two-col { grid-template-columns: 1fr; }
  .overall-agent-grid { grid-template-columns: 1fr 1fr; }
  .overall-table td { max-width: 150px; }
}
@media (max-width: 600px) {
  .overall-agent-grid { grid-template-columns: 1fr; }
}
</style>

<style src="./overall-notebook.css"></style>
