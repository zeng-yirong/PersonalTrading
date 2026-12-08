<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { workspaceLinks } from '../navigation'
import type { WorkspaceKey, WorkspaceLink } from '../navigation'
import type { ThemeMode } from '../types'

interface NavItem {
  key: WorkspaceKey
  label: string
  icon: string[]
}

const props = defineProps<{
  section: WorkspaceKey
  activeLink?: WorkspaceLink
  inDetail: boolean
  theme: ThemeMode
  asOf: string
}>()

const emit = defineEmits<{
  (e: 'navigate', section: WorkspaceKey): void
  (e: 'navigate-link', link: WorkspaceLink): void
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

const compact = window.matchMedia('(max-width: 980px)')
const mobile = ref(compact.matches)
const drawer = ref<HTMLDialogElement | null>(null)
const drawerOpen = ref(false)
const drawerSection = ref<WorkspaceKey>()
const expanded = computed(() => mobile.value && drawerSection.value ? drawerSection.value : props.section)
const nav = ref<HTMLElement | null>(null)

watch([expanded, drawerOpen, () => props.activeLink, nav], () => {
  if (mobile.value && !drawerOpen.value) return
  const list = nav.value
  const item = list?.querySelector('.nav-subitem[aria-current]')
    ?? list?.querySelector('.nav-sublist li:first-child .nav-subitem')
  if (!list || !item) return
  const bounds = list.getBoundingClientRect()
  const row = item.getBoundingClientRect()
  if (row.top < bounds.top) list.scrollTop += row.top - bounds.top
  if (row.bottom > bounds.bottom) list.scrollTop += row.bottom - bounds.bottom
}, { flush: 'post' })

function closeDrawer() {
  if (drawer.value?.open) drawer.value.close()
  drawerOpen.value = false
}

function syncLayout(event: MediaQueryListEvent) {
  if (!event.matches) closeDrawer()
  mobile.value = event.matches
}

function openDrawer() {
  if (!drawer.value || drawer.value.open) return
  drawerSection.value = props.section
  drawer.value.showModal()
  drawerOpen.value = true
}

function openItem(key: WorkspaceKey) {
  if (key === expanded.value) return
  // Previewing a group in the drawer doesn't mount anything until a leaf is selected.
  if (mobile.value) {
    drawerSection.value = key
    return
  }
  emit('navigate', key)
}

function openLink(link: WorkspaceLink) {
  emit('navigate-link', link)
  closeDrawer()
}

onMounted(() => compact.addEventListener('change', syncLayout))
onBeforeUnmount(() => compact.removeEventListener('change', syncLayout))
</script>

<template>
  <div class="mobile-nav">
    <button
      class="mobile-nav-toggle"
      type="button"
      aria-controls="workspace-drawer"
      aria-haspopup="dialog"
      :aria-expanded="drawerOpen"
      @click="openDrawer"
    >
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true">
        <path d="M4 6h16M4 12h16M4 18h16" />
      </svg>
      导航
    </button>
    <span>{{ activeLink?.label ?? items.find(item => item.key === section)?.label }}</span>
  </div>

  <dialog
    id="workspace-drawer"
    ref="drawer"
    class="workspace-drawer"
    aria-label="工作区导航"
    @keydown.esc.stop
    @close="drawerOpen = false"
    @click.self="closeDrawer"
  ></dialog>

  <Teleport v-if="drawer" to="#workspace-drawer" :disabled="!mobile">
  <aside class="nav-sidebar">
    <div class="side-brand">
      <div class="brand-mark">PT</div>
      <div class="brand-text">
        <strong>PersonalTrading</strong>
        <span>本地 A 股研究助手</span>
      </div>
      <button v-if="mobile" type="button" class="drawer-close" aria-label="关闭导航" @click="closeDrawer">×</button>
    </div>

    <nav ref="nav" class="nav-list" aria-label="主导航">
      <div v-for="item in items" :key="item.key" :class="{ 'nav-utility': item.key === 'ops' }">
      <button
        type="button"
        class="nav-item"
        :class="{ 'nav-parent': expanded === item.key }"
        :aria-expanded="expanded === item.key"
        :aria-disabled="expanded === item.key ? true : undefined"
        @click="openItem(item.key)"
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
        <svg class="nav-chevron" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true">
          <path d="m6 4 4 4-4 4" />
        </svg>
      </button>
      <ul v-if="expanded === item.key" class="nav-sublist" :aria-label="item.label">
        <li v-for="link in workspaceLinks[item.key]" :key="link.label">
          <button
            type="button"
            class="nav-subitem"
            :aria-current="link === activeLink ? (inDetail ? 'location' : 'page') : undefined"
            @click="openLink(link)"
          >{{ link.label }}</button>
        </li>
      </ul>
      </div>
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
  </Teleport>
</template>
