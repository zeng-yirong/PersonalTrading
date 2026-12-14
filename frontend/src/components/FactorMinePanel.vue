<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api } from '../api'
import type { AutoMineStatus, MiningCandidate, MiningJob } from '../types'

const emit = defineEmits<{ (e: 'open-zoo'): void }>()

const loading = ref(false)
const error = ref('')
const notice = ref('')
const jobs = ref<MiningJob[]>([])
const autoStatus = ref<AutoMineStatus | null>(null)
const autoLoading = ref(false)
const selectedJob = ref<number | null>(null)
const candidates = ref<MiningCandidate[]>([])
const jobDetail = ref<any>(null)
const mineForm = ref({
  source: 'templates',
  budget: 300,
  horizon: 20,
  rebalance: 20,
  promote: 3,
})
let pollTimer: ReturnType<typeof setInterval> | null = null
let autoTimer: ReturnType<typeof setInterval> | null = null

const statusText: Record<string, string> = {
  queued: '排队',
  running: '运行中',
  ok: '完成',
  error: '失败',
}
const statusTone: Record<string, string> = {
  queued: 'flat',
  running: 'align-ok',
  ok: 'up',
  error: 'down',
}
const hasQueue = computed(() =>
  jobs.value.some((job) => job.status === 'queued' || job.status === 'running'),
)

function messageOf(exc: unknown) {
  return exc instanceof Error ? exc.message : String(exc)
}

async function loadJobs() {
  try {
    const data = await api.factorMineJobs(20)
    jobs.value = data.jobs
  } catch (exc) {
    error.value = `挖掘任务加载失败：${messageOf(exc)}`
  }
}

async function loadAutoStatus() {
  try {
    autoStatus.value = await api.factorAutoMineStatus()
  } catch (exc) {
    error.value = `自动挖掘状态加载失败：${messageOf(exc)}`
  }
}

async function toggleAuto() {
  if (!autoStatus.value || autoLoading.value) return
  autoLoading.value = true
  error.value = ''
  try {
    autoStatus.value = await api.factorAutoMineConfig(!autoStatus.value.enabled)
    notice.value = autoStatus.value.enabled ? '自动挖掘已启用' : '自动挖掘已暂停'
  } catch (exc) {
    error.value = messageOf(exc)
  } finally {
    autoLoading.value = false
  }
}

async function runAuto(mode: 'daily' | 'weekly') {
  if (autoLoading.value) return
  autoLoading.value = true
  error.value = ''
  notice.value = ''
  try {
    const result = await api.factorAutoMineRun(mode)
    notice.value = `${mode === 'daily' ? '每日' : '每周'}自动任务：${JSON.stringify(result).slice(0, 160)}`
    await Promise.all([loadAutoStatus(), loadJobs()])
    startPolling()
  } catch (exc) {
    error.value = messageOf(exc)
  } finally {
    autoLoading.value = false
  }
}

async function submitMine() {
  if (loading.value) return
  loading.value = true
  error.value = ''
  notice.value = ''
  try {
    const result = await api.factorMine({
      ...mineForm.value,
      batch: `ui-${new Date().toISOString().slice(0, 10)}`,
    })
    notice.value = `任务 #${result.job_id} 已入队；worker 会异步执行`
    await loadJobs()
    startPolling()
  } catch (exc) {
    error.value = messageOf(exc)
  } finally {
    loading.value = false
  }
}

function startPolling() {
  if (pollTimer) return
  pollTimer = setInterval(async () => {
    await loadJobs()
    if (!hasQueue.value) {
      stopPolling()
    }
  }, 5000)
}

function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

async function openJob(id: number) {
  selectedJob.value = id
  try {
    const data = await api.factorMineJob(id)
    jobDetail.value = data.job
    candidates.value = data.candidates
  } catch (exc) {
    error.value = messageOf(exc)
  }
}

onMounted(async () => {
  await Promise.all([loadJobs(), loadAutoStatus()])
  if (hasQueue.value) startPolling()
  autoTimer = setInterval(loadAutoStatus, 30000)
})

onBeforeUnmount(() => {
  stopPolling()
  if (autoTimer) {
    clearInterval(autoTimer)
    autoTimer = null
  }
})
</script>

<template>
  <section class="panel card factor-mine">
    <div class="research-head">
      <div>
        <h3 style="margin: 0">自动挖掘</h3>
        <div class="sub-meta" style="margin-top: 4px">
          模板 / GP / AI 生成候选；API 只入队，由 `factor_worker.py` 异步执行
        </div>
      </div>
      <div style="display: flex; gap: 8px">
        <button class="btn ghost" :disabled="loading" @click="emit('open-zoo')">
          去因子动物园
        </button>
        <button class="btn ghost" :disabled="loading" @click="loadJobs">刷新任务</button>
      </div>
    </div>

    <div v-if="autoStatus" class="auto-card">
      <div class="auto-card-head">
        <div>
          <strong>自动挖掘：{{ autoStatus.enabled ? '已开启' : '已关闭' }}</strong>
          <span class="sub-meta" style="margin-left: 8px">
            每日 18:30 模板 50 + AI 3；每周六 09:00 模板 300 + GP 50 + AI 3 + review + governance；评估按因子类型自动分组
          </span>
        </div>
        <div style="display: flex; gap: 8px">
          <button class="btn ghost" :disabled="autoLoading" @click="toggleAuto">
            {{ autoStatus.enabled ? '暂停自动' : '启用自动' }}
          </button>
          <button class="btn ghost" :disabled="autoLoading" @click="runAuto('daily')">
            立即每日
          </button>
          <button class="btn ghost" :disabled="autoLoading" @click="runAuto('weekly')">
            立即每周
          </button>
        </div>
      </div>
      <div class="auto-card-grid">
        <span>下次每日 <strong>{{ autoStatus.next_run.daily }}</strong></span>
        <span>下次每周 <strong>{{ autoStatus.next_run.weekly }}</strong></span>
        <span>
          Worker
          <strong :class="autoStatus.worker.alive ? 'up' : 'down'">
            {{ autoStatus.worker.alive ? '正常' : '离线' }}
          </strong>
        </span>
        <span>队列 <strong>{{ autoStatus.queue.queued }} 排队 / {{ autoStatus.queue.running }} 运行</strong></span>
        <span>
          数据
          <strong :class="autoStatus.data.fresh ? 'up' : 'down'">
            {{ autoStatus.data.fresh ? '最新' : autoStatus.data.reason }}
          </strong>
        </span>
        <span>
          本周晋级
          <strong>{{ autoStatus.weekly_promotions.count }} / 10</strong>
        </span>
        <span>
          AI 今日
          <strong>{{ autoStatus.ai_usage.today.calls }} 次 ·
            {{ autoStatus.ai_usage.today.prompt_tokens + autoStatus.ai_usage.today.completion_tokens }} tokens
          </strong>
        </span>
        <span v-if="autoStatus.last_jobs.length">
          最近自动任务
          <strong>#{{ autoStatus.last_jobs[0].id }} · {{ autoStatus.last_jobs[0].source }}</strong>
        </span>
      </div>
      <div v-if="autoStatus.alerts.length" class="auto-alerts">
        <div v-for="alert in autoStatus.alerts" :key="alert">⚠ {{ alert }}</div>
      </div>
    </div>

    <div class="lab-form" style="margin-top: 12px">
      <label>
        来源
        <select v-model="mineForm.source" :disabled="loading">
          <option value="templates">模板枚举</option>
          <option value="gp">遗传规划</option>
          <option value="ai">AI 假设（需 key）</option>
        </select>
      </label>
      <label>
        候选数
        <input v-model.number="mineForm.budget" type="number" min="1" max="4000" :disabled="loading" />
      </label>
      <label>
        调仓
        <select v-model.number="mineForm.rebalance" :disabled="loading">
          <option :value="5">5日</option>
          <option :value="20">20日</option>
          <option :value="60">60日</option>
        </select>
      </label>
      <label>
        前瞻
        <select v-model.number="mineForm.horizon" :disabled="loading">
          <option :value="5">5日</option>
          <option :value="20">20日</option>
          <option :value="60">60日</option>
        </select>
      </label>
      <label>
        晋级上限
        <input v-model.number="mineForm.promote" type="number" min="0" max="10" :disabled="loading" />
      </label>
      <button class="btn" :disabled="loading" @click="submitMine">
        {{ loading ? '提交中…' : '提交挖掘' }}
      </button>
    </div>

    <div class="sub-meta" style="margin-top: 8px">
      提交后只是入队；需要 `python scripts/factor_worker.py --interval 5` 在跑。
    </div>

    <div v-if="error" class="error-bar" style="margin-top: 10px">{{ error }}</div>
    <div v-if="notice" class="sub-meta" style="margin-top: 8px">{{ notice }}</div>

    <div v-if="jobs.length" class="lab-table-wrap">
      <table class="screen-table">
        <thead>
          <tr>
            <th>#</th>
            <th>批次</th>
            <th>来源</th>
            <th>状态</th>
            <th>预算</th>
            <th>worker</th>
            <th>时间</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="job in jobs"
            :key="job.id"
            class="screen-row"
            :class="{ 'factor-row-active': selectedJob === job.id }"
            @click="openJob(job.id)"
          >
            <td class="mono">{{ job.id }}</td>
            <td>{{ job.batch }}</td>
            <td>{{ job.source }}</td>
            <td :class="statusTone[job.status]">{{ statusText[job.status] ?? job.status }}</td>
            <td>{{ job.budget }}</td>
            <td>{{ job.worker ?? '—' }}</td>
            <td class="sub-meta" style="margin: 0">{{ job.started_at }}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <div v-if="jobDetail" class="lab-detail">
      <div class="sub-meta" style="margin: 0 0 6px">
        任务 #{{ jobDetail.id }} · {{ statusText[jobDetail.status] ?? jobDetail.status }} · 候选
        {{ candidates.length }}
        <span v-if="jobDetail.error" class="down">｜{{ jobDetail.error }}</span>
      </div>
      <div v-for="item in candidates.slice(0, 30)" :key="item.id" class="lab-candidate">
        <span class="mono">{{ item.status }}</span>
        <span>{{ item.formula_text }}</span>
      </div>
    </div>

    <div v-if="!jobs.length" class="loading" style="margin-top: 12px">
      还没有挖掘任务；确认 worker 在跑后提交第一个任务。
    </div>
  </section>
</template>

<style scoped>
.factor-mine {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.auto-card {
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 10px 12px;
  background: var(--bg-soft);
}
.auto-card-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 10px;
  flex-wrap: wrap;
}
.auto-card-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 18px;
  margin-top: 8px;
  font-size: 12px;
  color: var(--muted);
}
.auto-card-grid strong {
  color: var(--text);
  font-weight: 500;
}
.auto-alerts {
  margin-top: 8px;
  padding: 6px 8px;
  border-left: 2px solid var(--down, #dc2626);
  color: var(--down, #dc2626);
  font-size: 12px;
  display: flex;
  flex-direction: column;
  gap: 3px;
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
.lab-form input,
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
.lab-detail {
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 10px;
  background: var(--bg-soft);
}
.lab-candidate {
  display: flex;
  gap: 10px;
  padding: 4px 0;
  font-size: 12px;
  border-bottom: 1px dashed var(--border);
}
.lab-candidate:last-child {
  border-bottom: none;
}
</style>
