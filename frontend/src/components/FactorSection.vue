<script setup lang="ts">
import { ref } from 'vue'
import FactorLibraryPanel from './FactorLibraryPanel.vue'
import FactorMinePanel from './FactorMinePanel.vue'
import FactorPanel from './FactorPanel.vue'
import FactorPortfolioPanel from './FactorPortfolioPanel.vue'
import FactorZooPanel from './FactorZooPanel.vue'

type FactorTab = 'library' | 'evaluate' | 'mine' | 'zoo' | 'portfolio'

const tab = ref<FactorTab>('evaluate')
const presetFactor = ref('')

const tabs: Array<{ key: FactorTab; label: string }> = [
  { key: 'library', label: '因子库' },
  { key: 'evaluate', label: '因子评估' },
  { key: 'mine', label: '自动挖掘' },
  { key: 'zoo', label: '因子动物园' },
  { key: 'portfolio', label: '组合回测' },
]

function openZoo() {
  tab.value = 'zoo'
}

function openPortfolio(name: string) {
  presetFactor.value = name
  tab.value = 'portfolio'
}
</script>

<template>
  <div class="factor-section">
    <div class="factor-module-tabs" role="tablist" aria-label="因子模块">
      <button
        v-for="item in tabs"
        :key="item.key"
        type="button"
        role="tab"
        class="chip"
        :class="{ active: tab === item.key }"
        :aria-selected="tab === item.key"
        @click="tab = item.key"
      >
        {{ item.label }}
      </button>
    </div>

    <!-- Keep mounted: switching directories should not discard an in-flight result. -->
    <FactorLibraryPanel v-show="tab === 'library'" />
    <FactorPanel v-show="tab === 'evaluate'" />
    <FactorMinePanel v-show="tab === 'mine'" @open-zoo="openZoo" />
    <FactorZooPanel v-show="tab === 'zoo'" @backtest="openPortfolio" />
    <FactorPortfolioPanel v-show="tab === 'portfolio'" :preset-factor="presetFactor" />
  </div>
</template>

<style scoped>
.factor-section {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.factor-module-tabs {
  display: flex;
  gap: 8px;
  padding: 0 2px;
  overflow-x: auto;
  flex-wrap: nowrap;
}
.factor-module-tabs::-webkit-scrollbar {
  height: 4px;
}
</style>
