<script setup lang="ts">
import { ref, watch } from 'vue'
import type { StockContextPayload } from '../types'
import DailyReviewPanel from './DailyReviewPanel.vue'
import OverallPanel from './OverallPanel.vue'
import TopicPanel from './TopicPanel.vue'

type TopicMode = 'single' | 'overall' | 'daily'

const props = defineProps<{
  activeTab?: TopicMode
}>()

const emit = defineEmits<{
  (e: 'context', payload: StockContextPayload): void
  (e: 'update:activeTab', value: TopicMode): void
}>()

const mode = ref<TopicMode>(props.activeTab ?? 'daily')
const overallOpened = ref(mode.value === 'overall')
const dailyOpened = ref(mode.value === 'daily')

function selectMode(next: TopicMode) {
  mode.value = next
  emit('update:activeTab', next)
  if (next === 'overall') overallOpened.value = true
  if (next === 'daily') dailyOpened.value = true
}

watch(
  () => props.activeTab,
  (next) => {
    if (next && next !== mode.value) {
      mode.value = next
      if (next === 'overall') overallOpened.value = true
      if (next === 'daily') dailyOpened.value = true
    }
  },
)
</script>

<template>
  <div class="topic-section">
    <div class="topic-mode-tabs">
      <button
        type="button"
        class="topic-mode-tab"
        :class="{ active: mode === 'daily' }"
        @click="selectMode('daily')"
      >
        今日复盘
      </button>
      <button
        type="button"
        class="topic-mode-tab"
        :class="{ active: mode === 'single' }"
        @click="selectMode('single')"
      >
        主题研究
      </button>
      <button
        type="button"
        class="topic-mode-tab"
        :class="{ active: mode === 'overall' }"
        @click="selectMode('overall')"
      >
        整体研究
      </button>
    </div>

    <DailyReviewPanel v-if="dailyOpened" v-show="mode === 'daily'" />
    <TopicPanel v-show="mode === 'single'" @context="$emit('context', $event)" />
    <OverallPanel v-if="overallOpened" v-show="mode === 'overall'" />
  </div>
</template>

<style scoped>
.topic-section { min-width: 0; }
.topic-mode-tabs {
  display: flex;
  align-items: baseline;
  gap: 6px;
  margin-bottom: 8px;
  flex-wrap: wrap;
}
.topic-mode-tab {
  padding: 5px 10px;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: var(--bg-soft);
  color: var(--muted);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.topic-mode-tab.active {
  border-color: var(--accent);
  background: var(--accent-soft);
  color: var(--accent-text);
  font-weight: 600;
}
</style>
