<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api } from '../api'
import type { FactorStatus, FactorZooItem } from '../types'

const emit = defineEmits<{ (e: 'backtest', name: string): void }>()

const loading = ref(false)
const error = ref('')
const notice = ref('')
const zoo = ref<FactorZooItem[]>([])
const summary = ref<Record<string, number>>({})
const statusFilter = ref<'' | FactorStatus>('')

const statusText: Record<string, string> = {
  candidate: '候选',
  validated: '已验证',
  watch: '观察',
  champion: '正式',
  retired: '退役',
  rejected: '拒绝',
}
const statusTone: Record<string, string> = {
  candidate: 'flat',
  validated: 'up',
  watch: 'align-ok',
  champion: 'up',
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
    const result = await api.factorWatch(name, 20, 30)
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

onMounted(loadZoo)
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
            <th>方向</th>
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
            <td class="mono">{{ item.direction > 0 ? '+' : item.direction }}</td>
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
  </section>
</template>

<style scoped>
.factor-zoo {
  display: flex;
  flex-direction: column;
  gap: 10px;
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
  color: #8fa0b5;
}
.lab-form select {
  background: #0f151d;
  border: 1px solid #223041;
  color: #e8eef6;
  padding: 5px 8px;
  border-radius: 4px;
}
.lab-table-wrap {
  overflow: auto;
  border: 1px solid #223041;
  border-radius: 6px;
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
