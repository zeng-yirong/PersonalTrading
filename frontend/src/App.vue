<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { api } from './api'
import { applyTheme, readTheme } from './theme'
import { readAppLocation, readViewState, workspaceFor, workspaceLinks, writeLocation } from './navigation'
import type { AgentTab, AppLocation, FactorTab, MarketTab, OpsTab, PaperTab, StrategyTab, TopicTab, ViewState, WorkspaceKey, WorkspaceLink } from './navigation'
import type {
  MarketOverview,
  SearchResult,
  SectionKey,
  StockContextPayload,
  StockRef,
  ThemeMode,
  WatchlistItem,
} from './types'
import AppSidebar from './components/AppSidebar.vue'
import SectionBoundary from './components/SectionBoundary.vue'
import StockContextMenu from './components/StockContextMenu.vue'
import TodayPanel from './components/TodayPanel.vue'
import WorkspaceLoading from './components/WorkspaceLoading.vue'

const AgentSection = defineAsyncComponent({ loader: () => import('./components/AgentSection.vue'), loadingComponent: WorkspaceLoading })
const StrategyPanel = defineAsyncComponent({ loader: () => import('./components/StrategyPanel.vue'), loadingComponent: WorkspaceLoading })
const PicksPanel = defineAsyncComponent({ loader: () => import('./components/PicksPanel.vue'), loadingComponent: WorkspaceLoading })
const PaperPanel = defineAsyncComponent({ loader: () => import('./components/PaperPanel.vue'), loadingComponent: WorkspaceLoading })
const FactorSection = defineAsyncComponent({ loader: () => import('./components/FactorSection.vue'), loadingComponent: WorkspaceLoading })
const MarketsPanel = defineAsyncComponent({ loader: () => import('./components/MarketsPanel.vue'), loadingComponent: WorkspaceLoading })
const OpsPanel = defineAsyncComponent({ loader: () => import('./components/OpsPanel.vue'), loadingComponent: WorkspaceLoading })
const StockDetail = defineAsyncComponent({ loader: () => import('./components/StockDetail.vue'), loadingComponent: WorkspaceLoading })
const TopicSection = defineAsyncComponent({ loader: () => import('./components/TopicSection.vue'), loadingComponent: WorkspaceLoading })

const theme = ref<ThemeMode>(readTheme())
const initial = readAppLocation()
const section = ref<SectionKey>(initial.section)
const topicTab = ref(initial.topicTab)
const marketTab = ref<MarketTab>(initial.marketTab ?? 'overview')
const strategyTab = ref<StrategyTab>(initial.strategyTab ?? 'screen')
const paperTab = ref<PaperTab>(initial.paperTab ?? 'positions')
const opsTab = ref<OpsTab>(initial.opsTab ?? 'ledger')
const agentTab = ref<AgentTab>(initial.agentTab ?? 'deep')
const factorTab = ref<FactorTab>(initial.factorTab ?? 'evaluate')
const workspace = computed(() => workspaceFor(section.value))
const returnTo = ref<ViewState['returnTo']>(readViewState()?.returnTo)
const detailSymbol = ref<string | null>(initial.detail?.symbol ?? null)
const detailKind = ref(initial.detail?.kind ?? 'stock')
const currentSymbol = ref<string | null>(detailSymbol.value ?? initial.researchSymbol ?? null)
const currentName = ref(readViewState()?.name ?? '')

const watchlist = ref<WatchlistItem[]>([])
const overview = ref<MarketOverview | null>(null)
const overviewLoading = ref(false)
const overviewError = ref('')
const error = ref('')

const watchBusy = ref(false)
const toast = ref('')

const contentScroll = ref<HTMLDivElement | null>(null)
const picksPanel = ref<InstanceType<typeof PicksPanel> | null>(null)
const detailPanel = ref<InstanceType<typeof StockDetail> | null>(null)
const detailView = ref(readViewState()?.detailView)

const activeWorkspaceLink = computed(() => workspaceLinks[workspace.value].find(isWorkspaceLinkActive))

function isWorkspaceLinkActive(link: WorkspaceLink) {
  return link.section === section.value
    && (link.section !== 'topic' || link.tab === topicTab.value)
    && (link.section !== 'strategy' || link.tab === strategyTab.value)
    && (link.section !== 'market' || link.tab === marketTab.value)
    && (link.section !== 'paper' || link.tab === paperTab.value)
    && (link.section !== 'ops' || link.tab === opsTab.value)
}

function openWorkspace(next: WorkspaceKey) {
  if (next !== workspace.value) navigate(next)
}

function openWorkspaceLink(link: WorkspaceLink) {
  if (link.section === 'topic') navigate('topic', link.tab)
  else if (link.section === 'strategy' || link.section === 'market' || link.section === 'paper' || link.section === 'ops') {
    if (isWorkspaceLinkActive(link) && !detailSymbol.value) return
    transition({
      ...locationNow(), section: link.section, detail: undefined, pickDate: undefined, researchSymbol: undefined,
      ...(link.section === 'strategy' && { strategyTab: link.tab }),
      ...(link.section === 'market' && { marketTab: link.tab }),
      ...(link.section === 'paper' && { paperTab: link.tab }),
      ...(link.section === 'ops' && { opsTab: link.tab }),
    })
  } else navigate(link.section)
}
let navigationId = 0
let pendingPicksRestore: (() => void) | undefined
let closingDetail = false
let pickDate = initial.pickDate
const priorScrollRestoration = window.history.scrollRestoration

const menu = reactive({
  open: false,
  x: 0,
  y: 0,
  symbol: '',
  name: '',
})

let toastTimer: ReturnType<typeof setTimeout> | null = null

function messageOf(exc: unknown): string {
  return exc instanceof Error ? exc.message : String(exc)
}

function showToast(text: string) {
  toast.value = text
  if (toastTimer) clearTimeout(toastTimer)
  toastTimer = setTimeout(() => {
    toast.value = ''
    toastTimer = null
  }, 2200)
}

applyTheme(theme.value)
watch(theme, (mode) => applyTheme(mode))

function setTheme(mode: ThemeMode) {
  theme.value = mode
}

function bareSymbol(symbol: string): string {
  const match = /^(\d{6})\.(SH|SZ|BJ)$/i.exec(symbol)
  return match ? match[1] : symbol
}

function watchlistName(symbol: string): string {
  const target = bareSymbol(symbol)
  return watchlist.value.find((item) => bareSymbol(item.symbol) === target)?.name ?? ''
}

const detailWatching = computed(() => {
  const symbol = detailSymbol.value
  if (!symbol) return false
  return watchlist.value.some((item) => bareSymbol(item.symbol) === symbol)
})

const menuWatching = computed(() => {
  if (!menu.open) return false
  return watchlist.value.some((item) => bareSymbol(item.symbol) === menu.symbol)
})

async function loadWatchlist() {
  try {
    watchlist.value = await api.watchlist()
  } catch (exc) {
    error.value = `自选列表加载失败：${messageOf(exc)}`
  }
}

async function loadOverview() {
  overviewLoading.value = true
  overviewError.value = ''
  try {
    overview.value = await api.marketOverview()
  } catch (exc) {
    overviewError.value = `大盘数据加载失败：${messageOf(exc)}`
  } finally {
    overviewLoading.value = false
  }
}

function locationNow(): AppLocation {
  return {
    section: section.value,
    topicTab: topicTab.value,
    marketTab: marketTab.value,
    strategyTab: strategyTab.value,
    paperTab: paperTab.value,
    opsTab: opsTab.value,
    agentTab: agentTab.value,
    factorTab: factorTab.value,
    researchSymbol: section.value === 'agent' ? currentSymbol.value ?? undefined : undefined,
    pickDate,
    ...(detailSymbol.value ? { detail: { symbol: detailSymbol.value, kind: detailKind.value } } : {}),
  }
}

function captureLocation(date = pickDate) {
  const view: ViewState = { ...readViewState(), top: contentScroll.value?.scrollTop ?? 0 }
  if (section.value === 'picks' && !detailSymbol.value) view.picks = picksPanel.value?.captureView()
  if (detailSymbol.value) view.detailView = detailPanel.value?.captureView()
  writeLocation('replace', { ...locationNow(), pickDate: date }, view)
}

function restoreLocation(location: AppLocation, view?: ViewState) {
  const id = ++navigationId
  pendingPicksRestore = undefined
  section.value = location.section
  if (location.section === 'topic') topicTab.value = location.topicTab
  if (location.section === 'market') marketTab.value = location.marketTab ?? 'overview'
  if (location.section === 'strategy') strategyTab.value = location.strategyTab ?? 'screen'
  if (location.section === 'paper') paperTab.value = location.paperTab ?? 'positions'
  if (location.section === 'ops') opsTab.value = location.opsTab ?? 'ledger'
  if (location.section === 'agent') agentTab.value = location.agentTab ?? 'deep'
  if (location.section === 'factor') factorTab.value = location.factorTab ?? 'evaluate'
  returnTo.value = view?.returnTo
  pickDate = location.pickDate
  detailKind.value = location.detail?.kind ?? 'stock'
  detailView.value = view?.detailView
  detailSymbol.value = location.detail?.symbol ?? null
  if (location.detail) {
    currentSymbol.value = location.detail.symbol
    currentName.value = view?.name || watchlistName(location.detail.symbol)
  } else if (location.section === 'agent') {
    currentSymbol.value = location.researchSymbol ?? null
    currentName.value = view?.name || (currentSymbol.value ? watchlistName(currentSymbol.value) : '')
  }
  menu.open = false
  const restore = async (allowRetry = true) => {
    if (id !== navigationId) return
    let picksReady = true
    if (location.section === 'picks' && !location.detail) {
      picksReady = await picksPanel.value?.restoreView(view?.picks, location.pickDate) ?? false
    }
    if (id !== navigationId || !contentScroll.value) return
    if (view?.picks || !location.pickDate || location.detail) {
      contentScroll.value.scrollTop = view?.top ?? 0
    }
    // On reload the recommendation rows may not exist yet; retry when they arrive.
    if (allowRetry && !picksReady) {
      pendingPicksRestore = () => { void restore(false) }
    }
  }
  void nextTick(restore)
}

function onPicksReady() {
  const retry = pendingPicksRestore
  pendingPicksRestore = undefined
  retry?.()
}

function onPopState() {
  closingDetail = false
  restoreLocation(readAppLocation(), readViewState())
}

function openDetail(symbol: string, name = '', kind: 'stock' | 'index' = 'stock', date?: string) {
  // 指数代码带交易所后缀（000300.SH），不能像个股那样去掉
  const target = kind === 'index' ? symbol : bareSymbol(symbol)
  if (!target) return
  if (detailSymbol.value === target && detailKind.value === kind) return
  const fromDetail = Boolean(detailSymbol.value)
  const view: ViewState = { top: 0, name, hasListEntry: !fromDetail || readViewState()?.hasListEntry }
  captureLocation(date)
  const next = { ...locationNow(), pickDate: date ?? pickDate, detail: { symbol: target, kind } }
  writeLocation(fromDetail ? 'replace' : 'push', next, view)
  error.value = ''
  restoreLocation(next, view)
}

function onSelectSymbol(symbol: string) {
  openDetail(symbol)
}

function onSelectRef(payload: StockRef) {
  openDetail(payload.symbol, payload.name, payload.kind ?? 'stock')
}

function onPickSelect(pick: { symbol: string; name: string; date?: string }) {
  openDetail(pick.symbol, pick.name, 'stock', pick.date)
}

function closeDetail() {
  if (closingDetail) return
  if (readViewState()?.hasListEntry) {
    goBack()
    return
  }
  const next = { ...locationNow(), detail: undefined }
  writeLocation('replace', next, { top: 0 })
  restoreLocation(next)
}

function toggleCurrentWatch() {
  const symbol = detailSymbol.value ?? currentSymbol.value
  if (!symbol) return
  void toggleWatch(symbol, currentName.value)
}

function transition(location: AppLocation, view: ViewState = { top: 0 }, replace = false) {
  if (!replace) captureLocation()
  writeLocation(replace ? 'replace' : 'push', location, view)
  restoreLocation(location, view)
}

function startResearch(tab: AgentTab = 'deep') {
  if (!detailSymbol.value || detailKind.value === 'index') return
  transition(
    { section: 'agent', topicTab: topicTab.value, agentTab: tab, researchSymbol: detailSymbol.value },
    { top: 0, name: currentName.value, returnTo: 'detail' },
  )
}

function onAgentSelect(payload: StockRef, tab = agentTab.value) {
  const target = bareSymbol(payload.symbol)
  if (!target) return
  changeAgentTab(tab, target, payload.name)
}

function changeAgentTab(tab: AgentTab, symbol = currentSymbol.value, name = currentName.value) {
  if (tab === agentTab.value && symbol === currentSymbol.value) return
  const location = { ...locationNow(), agentTab: tab, researchSymbol: symbol ?? undefined }
  // Keep the originating detail immediately behind all modes of this research visit.
  transition(location, { top: 0, name, returnTo: returnTo.value }, returnTo.value === 'detail')
}

function backToDetail() {
  if (returnTo.value === 'detail') goBack()
  else if (currentSymbol.value) {
    const location: AppLocation = {
      section: 'market', topicTab: topicTab.value, marketTab: marketTab.value,
      detail: { symbol: currentSymbol.value, kind: 'stock' },
    }
    transition(location, { top: 0, name: currentName.value }, true)
  }
}

function goBack() {
  if (closingDetail) return
  captureLocation()
  closingDetail = true
  window.history.back()
}

function changeStrategyTab(tab: StrategyTab, from?: 'screen' | 'library') {
  if (tab !== strategyTab.value) transition({ ...locationNow(), strategyTab: tab }, { top: 0, returnTo: from })
}

function changeFactorTab(tab: FactorTab) {
  if (tab !== factorTab.value) transition({ ...locationNow(), factorTab: tab })
}

function navigate(next: SectionKey, tab = topicTab.value) {
  if (next === section.value && !detailSymbol.value && (next !== 'topic' || tab === topicTab.value)) return
  transition({
    section: next, topicTab: tab, marketTab: marketTab.value, strategyTab: strategyTab.value,
    paperTab: paperTab.value, opsTab: opsTab.value,
    agentTab: agentTab.value, factorTab: factorTab.value,
    researchSymbol: next === 'agent' ? currentSymbol.value ?? undefined : undefined,
  }, { top: 0, name: next === 'agent' ? currentName.value : undefined })
}

function openDaily() {
  navigate('topic', 'daily')
}

async function addToWatchlist(payload: StockRef) {
  if (watchBusy.value) return
  watchBusy.value = true
  const target = bareSymbol(payload.symbol)
  try {
    await api.addWatchlist(target, payload.name)
    await loadWatchlist()
    showToast(`${payload.name || watchlistName(target) || target} 已加入自选`)
  } catch (exc) {
    showToast(`加入自选失败：${messageOf(exc)}`)
  } finally {
    watchBusy.value = false
  }
}

async function removeFromWatchlist(symbol: string) {
  if (watchBusy.value) return
  watchBusy.value = true
  const target = bareSymbol(symbol)
  const name = watchlistName(target)
  try {
    await api.removeWatchlist(target)
    await loadWatchlist()
    showToast(`${name || target} 已移出自选`)
  } catch (exc) {
    showToast(`移出自选失败：${messageOf(exc)}`)
  } finally {
    watchBusy.value = false
  }
}

async function toggleWatch(symbol: string, name: string) {
  const target = bareSymbol(symbol)
  const exists = watchlist.value.some((item) => bareSymbol(item.symbol) === target)
  if (exists) await removeFromWatchlist(target)
  else await addToWatchlist({ symbol: target, name })
}

async function addFromSearch(item: SearchResult) {
  await addToWatchlist({ symbol: item.symbol, name: item.name })
  openDetail(item.symbol, item.name)
}

function openContext(payload: StockContextPayload) {
  menu.open = true
  menu.x = payload.x
  menu.y = payload.y
  menu.symbol = bareSymbol(payload.symbol)
  menu.name = payload.name
}

function menuDetail() {
  const { symbol, name } = menu
  menu.open = false
  openDetail(symbol, name)
}

function menuToggleWatch() {
  const { symbol, name } = menu
  menu.open = false
  void toggleWatch(symbol, name)
}

async function copyCode(symbol: string) {
  try {
    if (!navigator.clipboard) throw new Error('clipboard unavailable')
    await navigator.clipboard.writeText(symbol)
    showToast(`已复制 ${symbol}`)
  } catch {
    try {
      const area = document.createElement('textarea')
      area.value = symbol
      area.style.position = 'fixed'
      area.style.top = '-1000px'
      area.style.opacity = '0'
      document.body.appendChild(area)
      area.select()
      document.execCommand('copy')
      document.body.removeChild(area)
      showToast(`已复制 ${symbol}`)
    } catch {
      showToast('复制失败，请手动选择代码')
    }
  }
}

function menuCopy() {
  const symbol = menu.symbol
  menu.open = false
  void copyCode(symbol)
}

function onKeydown(event: KeyboardEvent) {
  if (event.key !== 'Escape') return
  if (menu.open) {
    menu.open = false
    return
  }
  if (detailSymbol.value) closeDetail()
}

function onPointerDown(event: PointerEvent) {
  if (!menu.open) return
  const target = event.target as Node | null
  const el = document.querySelector('.ctx-menu')
  if (target && el?.contains(target)) return
  menu.open = false
}

function onScroll() {
  if (menu.open) menu.open = false
}

function onResize() {
  if (menu.open) menu.open = false
}

onMounted(() => {
  window.history.scrollRestoration = 'manual'
  window.addEventListener('popstate', onPopState)
  restoreLocation(initial, readViewState())
  void loadWatchlist()
  void loadOverview()
  window.addEventListener('keydown', onKeydown)
  window.addEventListener('pointerdown', onPointerDown)
  window.addEventListener('scroll', onScroll, true)
  window.addEventListener('resize', onResize)
})

onBeforeUnmount(() => {
  window.history.scrollRestoration = priorScrollRestoration
  window.removeEventListener('popstate', onPopState)
  window.removeEventListener('keydown', onKeydown)
  window.removeEventListener('pointerdown', onPointerDown)
  window.removeEventListener('scroll', onScroll, true)
  window.removeEventListener('resize', onResize)
  if (toastTimer) clearTimeout(toastTimer)
})
</script>

<template>
  <div class="app-frame">
    <AppSidebar
      :section="workspace"
      :active-link="activeWorkspaceLink"
      :in-detail="!!detailSymbol"
      :theme="theme"
      :as-of="overview?.as_of || ''"
      @navigate="openWorkspace"
      @navigate-link="openWorkspaceLink"
      @theme="setTheme"
    />

    <div ref="contentScroll" class="content-scroll">
      <main class="content">
        <div v-if="error" class="error-bar">{{ error }}</div>

        <div v-show="!detailSymbol" class="section-host">
          <SectionBoundary :section-key="section">
            <KeepAlive :max="9">
            <TodayPanel
              v-if="section === 'today'"
              :market-as-of="overview?.as_of || ''"
              @daily="openDaily"
              @picks="navigate('picks')"
            />
            <MarketsPanel
              v-else-if="section === 'market'"
              :tab="marketTab"
              :overview="overview"
              :overview-loading="overviewLoading"
              :overview-error="overviewError"
              :items="watchlist"
              :selected="currentSymbol"
              :busy="watchBusy"
              @refresh="loadOverview"
              @select-ref="onSelectRef"
              @select="onSelectSymbol"
              @add="addFromSearch"
              @remove="removeFromWatchlist"
              @watch="addToWatchlist"
              @context="openContext"
              @open-daily="openDaily"
            />
            <StrategyPanel
              v-else-if="section === 'strategy'"
              :tab="strategyTab"
              :backtest-origin="returnTo === 'screen' || returnTo === 'library' ? returnTo : undefined"
              @tab="changeStrategyTab"
              @return-source="goBack"
              @select="onSelectSymbol"
              @context="openContext"
            />
            <PicksPanel v-else-if="section === 'picks'" ref="picksPanel" @select="onPickSelect" @ready="onPicksReady" />
            <PaperPanel
              v-else-if="section === 'paper'"
              :tab="paperTab"
              @select="onSelectSymbol"
              @context="openContext"
            />
            <TopicSection
              v-else-if="section === 'topic'"
              :active-tab="topicTab"
              @context="openContext"
            />
            <FactorSection v-else-if="section === 'factor'" :tab="factorTab" @tab="changeFactorTab" />
            <AgentSection
              v-else-if="section === 'agent'"
              :symbol="currentSymbol"
              :name="currentName"
              :view="agentTab"
              :return-to-detail="returnTo === 'detail'"
              @select="onAgentSelect"
              @tab="changeAgentTab"
              @return-detail="backToDetail"
            />
            <OpsPanel v-else :tab="opsTab" />
            </KeepAlive>
          </SectionBoundary>
        </div>

        <SectionBoundary v-if="detailSymbol" :section-key="`${detailKind}:${detailSymbol}`">
        <StockDetail
          :key="`${detailKind}:${detailSymbol}`"
          ref="detailPanel"
          :symbol="detailSymbol"
          :initial-view="detailView"
          :kind="detailKind"
          :name="currentName"
          :watching="detailWatching"
          :busy="watchBusy"
          @close="closeDetail"
          @toggle-watch="toggleCurrentWatch"
          @research="startResearch"
        />
        </SectionBoundary>

        <footer class="footer">
          目标价、期望收益与买卖动作均为模型推算，不保证准确；仅供个人研究使用，据此操作风险自担
        </footer>
      </main>
    </div>

    <StockContextMenu
      v-if="menu.open"
      :x="menu.x"
      :y="menu.y"
      :symbol="menu.symbol"
      :name="menu.name"
      :watching="menuWatching"
      @close="menu.open = false"
      @detail="menuDetail"
      @toggle-watch="menuToggleWatch"
      @copy="menuCopy"
    />

    <Transition name="toast">
      <div v-if="toast" class="toast" role="status">{{ toast }}</div>
    </Transition>
  </div>
</template>
