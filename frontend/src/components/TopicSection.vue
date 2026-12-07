<script setup lang="ts">
import { ref, watch } from 'vue'
import type { TopicTab } from '../navigation'
import type { StockContextPayload } from '../types'
import DailyReviewPanel from './DailyReviewPanel.vue'
import OverallPanel from './OverallPanel.vue'
import TopicPanel from './TopicPanel.vue'

const props = defineProps<{
  activeTab: TopicTab
}>()

const emit = defineEmits<{
  (e: 'context', payload: StockContextPayload): void
}>()

const overallOpened = ref(props.activeTab === 'overall')
const dailyOpened = ref(props.activeTab === 'daily')

watch(
  () => props.activeTab,
  (next) => {
    if (next === 'overall') overallOpened.value = true
    if (next === 'daily') dailyOpened.value = true
  },
)
</script>

<template>
  <div class="topic-section">
    <DailyReviewPanel v-if="dailyOpened" v-show="activeTab === 'daily'" />
    <TopicPanel v-show="activeTab === 'single'" @context="emit('context', $event)" />
    <OverallPanel v-if="overallOpened" v-show="activeTab === 'overall'" />
  </div>
</template>

<style scoped>
.topic-section { min-width: 0; }
</style>
