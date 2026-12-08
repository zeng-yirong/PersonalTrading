<script setup lang="ts">
import { reactive, watch } from 'vue'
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

const props = defineProps<{
  tab: MarketTab
  overview: MarketOverview | null
  overviewLoading: boolean
  overviewError: string
  items: WatchlistItem[]
  selected: string | null
  busy: boolean
}>()

const emit = defineEmits<{
  (e: 'refresh'): void
  (e: 'select-ref', payload: StockRef): void
  (e: 'select', symbol: string): void
  (e: 'context', payload: StockContextPayload): void
  (e: 'open-daily'): void
  (e: 'add', item: SearchResult): void
  (e: 'remove', symbol: string): void
  (e: 'watch', payload: StockRef): void
}>()

// Mount each page on first visit; keep filters and pagination on later switches.
const visited = reactive(new Set<MarketTab>())
watch(() => props.tab, tab => visited.add(tab), { immediate: true })
</script>

<template>
  <div class="section-stack">
    <div v-if="visited.has('overview')" v-show="tab === 'overview'" class="workbench-page">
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

    <div v-if="visited.has('watchlist')" v-show="tab === 'watchlist'">
      <WatchlistPanel
        :items="items"
        :selected="selected"
        :busy="busy"
        :as-of="overview?.as_of"
        @select="emit('select', $event)"
        @add="emit('add', $event)"
        @remove="emit('remove', $event)"
        @context="emit('context', $event)"
      />
    </div>

    <div v-if="visited.has('universe')" v-show="tab === 'universe'">
      <UniversePanel
        @select="emit('select-ref', $event)"
        @context="emit('context', $event)"
        @watch="emit('watch', $event)"
      />
    </div>
  </div>
</template>
