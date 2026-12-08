<script setup lang="ts">
import { onBeforeUnmount, ref } from 'vue'
import type { ResearchCommentary } from '../types'

const props = defineProps<{
  label: string
  request: () => Promise<ResearchCommentary>
  disabled?: boolean
}>()
const busy = ref(false)
const result = ref<ResearchCommentary | null>(null)
const error = ref('')
let active = true
onBeforeUnmount(() => { active = false })

async function run() {
  if (busy.value || props.disabled) return
  busy.value = true
  error.value = ''
  result.value = null
  try {
    const value = await props.request()
    if (active) result.value = value
  } catch (exc) {
    if (active) error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    if (active) busy.value = false
  }
}
</script>

<template>
  <div class="research-commentary">
    <button type="button" class="btn ghost" :disabled="busy || disabled" @click="run">
      {{ busy ? '复核中…' : label }}
    </button>
    <span class="sub-meta">硬门槛先判定，模型只做解释（可能消耗额度）。</span>
    <p v-if="busy" class="sub-meta" role="status">正在复核，请稍候。</p>
    <p v-if="error" class="warning-bar" role="alert">复核失败：{{ error }}</p>
    <div v-if="result" class="research-commentary-result" role="region" :aria-label="`${label}结果`">
      <strong>硬门槛结论：{{ result.verdict }}</strong>
      <span v-if="result.skill" class="sub-meta"> · {{ result.skill }}</span>
      <ul>
        <li v-for="item in result.rubric" :key="item.name">
          <strong>{{ item.passed ? '通过' : '未通过' }}</strong>
          {{ item.name }}：{{ item.value ?? '缺数据' }}（{{ item.rule }}）
        </li>
      </ul>
      <p v-if="result.error" class="sub-meta">模型说明不可用：{{ result.error }}</p>
      <p v-else-if="!result.text" class="sub-meta">没有模型说明，以上为规则判定。</p>
      <p v-if="result.text">{{ result.text }}</p>
      <ul v-if="Array.isArray(result.risks) && result.risks.length">
        <li v-for="(risk, index) in result.risks" :key="index">{{ risk }}</li>
      </ul>
      <p v-if="result.next"><strong>下一步：</strong>{{ result.next }}</p>
    </div>
  </div>
</template>

<style scoped>
.research-commentary { display: grid; justify-items: start; gap: 6px; margin: 10px 0; min-width: 0; }
.research-commentary-result { width: 100%; border-block-start: 1px solid var(--border); padding-top: 8px; overflow-wrap: anywhere; }
.research-commentary-result p, .research-commentary-result ul { margin: 6px 0; }
.research-commentary-result ul { padding-inline-start: 1.3em; }
</style>
