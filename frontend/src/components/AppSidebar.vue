<script setup lang="ts">
import type { WorkspaceKey } from '../navigation'
import type { ThemeMode } from '../types'

interface NavItem {
  key: WorkspaceKey
  label: string
  icon: string[]
}

defineProps<{
  section: WorkspaceKey
  theme: ThemeMode
  asOf: string
}>()

const emit = defineEmits<{
  (e: 'navigate', section: WorkspaceKey): void
  (e: 'theme', theme: ThemeMode): void
}>()

const items: readonly NavItem[] = [
  {
    key: 'today',
    label: '今日',
    icon: ['M4 5h16v15H4z', 'M4 9h16', 'M8 3v4M16 3v4', 'M8 13h4m-4 3h8'],
  },
  {
    key: 'market',
    label: '行情',
    icon: ['M4 19V5', 'M4 19h16', 'M7 15l4-5 3 3 5-7'],
  },
  {
    key: 'topic',
    label: '研究',
    icon: ['M12 3l9 5-9 5-9-5 9-5z', 'M3 13l9 5 9-5'],
  },
  {
    key: 'strategy',
    label: '策略实验室',
    icon: ['M4 5h16', 'M7 10h10', 'M10 15h4', 'M4 20l5-3 4 2 6-4'],
  },
  {
    key: 'paper',
    label: '模拟组合',
    icon: ['M4 7h16v10H4z', 'M8 12h8', 'M12 8v8'],
  },
  {
    key: 'ops',
    label: '数据与运维',
    icon: ['M12 3l7 3v5c0 4.4-2.9 7.6-7 9-4.1-1.4-7-4.6-7-9V6z', 'M9.5 12l1.8 1.8 3.4-3.6'],
  },
]
</script>

<template>
  <aside class="nav-sidebar">
    <div class="side-brand">
      <div class="brand-mark">PT</div>
      <div class="brand-text">
        <strong>PersonalTrading</strong>
        <span>本地 A 股研究助手</span>
      </div>
    </div>

    <nav class="nav-list" aria-label="主导航">
      <button
        v-for="item in items"
        :key="item.key"
        type="button"
        class="nav-item"
        :class="{ active: section === item.key, 'nav-utility': item.key === 'ops' }"
        :aria-current="section === item.key ? 'page' : undefined"
        @click="emit('navigate', item.key)"
      >
        <span class="nav-icon" aria-hidden="true">
          <svg
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="1.7"
            stroke-linecap="round"
            stroke-linejoin="round"
          >
            <path v-for="(d, index) in item.icon" :key="index" :d="d" />
          </svg>
        </span>
        <span class="nav-label">{{ item.label }}</span>
      </button>
    </nav>

    <div class="side-bottom">
      <div class="theme-switch" role="group" aria-label="主题切换">
        <button
          type="button"
          class="theme-option"
          :class="{ active: theme === 'light' }"
          :aria-pressed="theme === 'light'"
          @click="emit('theme', 'light')"
        >
          <span class="theme-glyph" aria-hidden="true">☀</span>
          <span class="theme-text">白天</span>
        </button>
        <button
          type="button"
          class="theme-option"
          :class="{ active: theme === 'dark' }"
          :aria-pressed="theme === 'dark'"
          @click="emit('theme', 'dark')"
        >
          <span class="theme-glyph" aria-hidden="true">☾</span>
          <span class="theme-text">黑夜</span>
        </button>
      </div>

      <div class="side-asof">
        <span>数据截至</span>
        <strong>{{ asOf || '—' }}</strong>
      </div>
      <div class="side-foot">仅供个人研究 · 不构成投资建议</div>
    </div>
  </aside>
</template>
