<script setup lang="ts">
import { nextTick, ref } from 'vue'
import type { StrategyTab } from '../navigation'
import type { ScreenQueryPayload, StockContextPayload, StrategyRow } from '../types'
import BacktestSection from './BacktestSection.vue'
import ScreenPanel from './ScreenPanel.vue'
import StrategyLibrary from './StrategyLibrary.vue'

/**
 * 「策略」模块 = 选股 + 回测，共用同一份条件。
 *
 * 两块面板本来就是同一个 DSL（ScreenQuery）：筛什么就回测什么。之前它们是两个
 * 导航项，靠 `@backtest` 事件跳模块，条件在跳转时复制一次；现在只是把跳转换成
 * 页内切 tab，条件不再离开这个模块。
 *
 * 两块都用 v-show 而不是 v-if：切回来时筛选结果和回测参数都还在。
 */
defineProps<{ tab: StrategyTab; backtestOrigin?: 'screen' | 'library' }>()
const backtest = ref<InstanceType<typeof BacktestSection> | null>(null)
const screener = ref<InstanceType<typeof ScreenPanel> | null>(null)
const json = ref('')
const jsonNote = ref('')

const emit = defineEmits<{
  (e: 'tab', tab: StrategyTab, from?: 'screen' | 'library'): void
  (e: 'return-source'): void
  (e: 'select', symbol: string): void
  (e: 'context', payload: StockContextPayload): void
}>()

async function onBacktest(query: ScreenQueryPayload) {
  emit('tab', 'backtest', 'screen')
  await nextTick()
  await backtest.value?.runWith(query)
}

/** 策略库点「用它回测」：带入条件 + 该策略的推荐参数并直接开跑。 */
async function onLibraryBacktest(row: StrategyRow) {
  emit('tab', 'backtest', 'library')
  await nextTick()
  await backtest.value?.playStrategy(row)
}

/** 不经过选股也能跑：直接粘一份条件 JSON（老「回测」模块的独立入口）。 */
async function runFromJson() {
  jsonNote.value = ''
  const text = json.value.trim()
  if (!text) return
  let parsed: ScreenQueryPayload
  try {
    parsed = JSON.parse(text) as ScreenQueryPayload
  } catch (exc) {
    jsonNote.value = `JSON 解析失败：${exc instanceof Error ? exc.message : String(exc)}`
    return
  }
  if (!Array.isArray(parsed?.filters) || !parsed.filters.length) {
    jsonNote.value = '条件里至少要有一个 filter'
    return
  }
  await nextTick()
  await backtest.value?.runWith(parsed)
  jsonNote.value = '已按粘贴的条件回测'
}

</script>

<template>
  <div class="section-stack">
    <div v-show="tab === 'library'">
      <StrategyLibrary @backtest="onLibraryBacktest" @grades-updated="screener?.loadPresets()" />
    </div>

    <div v-show="tab === 'screen'">
      <ScreenPanel
        ref="screener"
        @select="emit('select', $event)"
        @backtest="onBacktest"
        @context="emit('context', $event)"
      />
    </div>

    <div v-show="tab === 'backtest'">
      <details class="strategy-json">
        <summary>直接粘贴条件 JSON（不经过选股也能回测）</summary>
        <textarea
          v-model="json"
          rows="5"
          spellcheck="false"
          placeholder='{"filters":[{"field":"pe_ttm","op":"<=","value":20}],"limit":30}'
        />
        <div class="strategy-json-foot">
          <button type="button" class="btn ghost" :disabled="!json.trim()" @click="runFromJson">
            用这段 JSON 回测
          </button>
          <span v-if="jsonNote" class="sub-meta">{{ jsonNote }}</span>
        </div>
      </details>

      <BacktestSection
        ref="backtest"
        @select="emit('select', $event)"
        @context="emit('context', $event)"
      >
        <template #actions>
          <button v-if="backtestOrigin" class="btn ghost" @click="emit('return-source')">
            {{ backtestOrigin === 'screen' ? '返回原筛选' : '返回策略库' }}
          </button>
        </template>
      </BacktestSection>
    </div>
  </div>
</template>
