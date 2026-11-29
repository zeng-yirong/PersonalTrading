<script setup lang="ts">
import { ref } from 'vue'
import type { StockContextPayload } from '../types'
import OverallPanel from './OverallPanel.vue'
import TopicPanel from './TopicPanel.vue'

defineEmits<{
  (e: 'context', payload: StockContextPayload): void
}>()

const mode = ref<'single' | 'overall'>('single')
const overallOpened = ref(false)

function selectMode(next: 'single' | 'overall') {
  mode.value = next
  if (next === 'overall') overallOpened.value = true
}
</script>

<template>
  <div class="topic-section">
    <div class="topic-mode-tabs">
      <button
        type="button"
        class="topic-mode-tab"
        :class="{ active: mode === 'single' }"
        @click="selectMode('single')"
      >
        单主题研究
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
