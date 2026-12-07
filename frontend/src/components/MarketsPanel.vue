<script setup lang="ts">
import type { MarketTab } from '../navigation'
import type {
  MarketOverview,
  StockContextPayload,
  SearchResult,
  StockRef,
  WatchlistItem,
} from '../types'
import MarketOverviewPanel from './MarketOverview.vue'
import UniversePanel from './UniversePanel.vue'
import WatchlistPanel from './WatchlistPanel.vue'

/**
 * 「行情」模块 = 大盘 / 自选 / 全市场 三个页签。
 *
 * 三块面板本身完全独立（各自拉自己的数据），这里只做导航收纳：以前它们是三个
 * 侧边栏项，合并后侧边栏少两项，和「研究」「策略研究」的内部 tab 结构一致。
 * 用 v-show 而不是 v-if：切回来时大盘的滚动位置、全市场的页码和筛选都还在。
 */
defineProps<{
  tab: MarketTab
  overview: MarketOverview | null
  overviewLoading: boolean
  overviewError: string
  items: WatchlistItem[]
  selected: string | null
  busy: boolean
}>()

const emit = defineEmits<{
  (e: 'tab', value: MarketTab): void
  (e: 'refresh'): void
  (e: 'select-ref', payload: StockRef): void
  (e: 'select', symbol: string): void
  (e: 'context', payload: StockContextPayload): void
  (e: 'open-daily'): void
  (e: 'add', item: SearchResult): void
  (e: 'remove', symbol: string): void
  (e: 'watch', payload: StockRef): void
}>()

const TABS: Array<{ key: MarketTab; label: string }> = [
  { key: 'overview', label: '大盘' },
  { key: 'watchlist', label: '自选' },
  { key: 'universe', label: '全市场' },
]
</script>

<template>
  <div class="section-stack">
    <div class="strategy-tabs">
      <button
        v-for="item in TABS"
        :key="item.key"
        type="button"
        class="strategy-tab"
        :class="{ active: tab === item.key }"
        @click="emit('tab', item.key)"
      >
        {{ item.label }}<template v-if="item.key === 'watchlist' && items.length"> {{ items.length }}</template>
      </button>
    </div>

    <div v-show="tab === 'overview'">
      <MarketOverviewPanel
        :data="overview"
        :loading="overviewLoading"
        :error="overviewError"
        @refresh="emit('refresh')"
        @select="emit('select-ref', $event)"
        @context="emit('context', $event)"
        @open-daily="emit('open-daily')"
      />
    </div>

    <div v-show="tab === 'watchlist'">
      <WatchlistPanel
        :items="items"
        :selected="selected"
        :busy="busy"
        @select="emit('select', $event)"
        @add="emit('add', $event)"
        @remove="emit('remove', $event)"
        @context="emit('context', $event)"
      />
    </div>

    <div v-show="tab === 'universe'">
      <UniversePanel
        @select="emit('select-ref', $event)"
        @context="emit('context', $event)"
        @watch="emit('watch', $event)"
      />
    </div>
  </div>
</template>
