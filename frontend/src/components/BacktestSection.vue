<script setup lang="ts">
import { ref } from 'vue'
import type { ScreenQueryPayload, StockContextPayload } from '../types'
import BacktestPanel from './BacktestPanel.vue'

const backtest = ref<InstanceType<typeof BacktestPanel> | null>(null)

const emit = defineEmits<{
  (e: 'select', symbol: string): void
  (e: 'context', payload: StockContextPayload): void
}>()

async function runWith(query: ScreenQueryPayload) {
  await backtest.value?.runWith(query)
}

/** 从策略库带入：条件 + 推荐参数，并直接开跑。 */
async function playStrategy(row: {
  id: string
  name: string
  query: ScreenQueryPayload
}) {
  await backtest.value?.playStrategy(row)
}

defineExpose({ runWith, playStrategy })
</script>

<template>
  <div class="section-stack">
    <BacktestPanel ref="backtest" @select="emit('select', $event)" @context="emit('context', $event)">
      <template #actions><slot name="actions" /></template>
      <template #condition-editor><slot name="condition-editor" /></template>
    </BacktestPanel>
  </div>
</template>
