import type { SectionKey, StockRange } from './types'

export type TopicTab = 'single' | 'overall' | 'daily'
export type MarketTab = 'overview' | 'watchlist' | 'universe'
export type StrategyTab = 'screen' | 'backtest' | 'library'
export type AgentTab = 'deep' | 'quick' | 'scan'
export type FactorTab = 'library' | 'evaluate' | 'mine' | 'zoo' | 'portfolio'
export type SecurityKind = 'stock' | 'index'
export type WorkspaceKey = Exclude<SectionKey, 'picks' | 'agent' | 'factor'>

export function workspaceFor(section: SectionKey): WorkspaceKey {
  if (section === 'picks') return 'today'
  if (section === 'agent') return 'topic'
  if (section === 'factor') return 'strategy'
  return section
}
export interface DetailView {
  tab: 'intraday' | 'day' | 'week' | 'month'
  span: StockRange
}

export interface AppLocation {
  section: SectionKey
  topicTab: TopicTab
  marketTab?: MarketTab
  strategyTab?: StrategyTab
  agentTab?: AgentTab
  factorTab?: FactorTab
  researchSymbol?: string
  detail?: { symbol: string; kind: SecurityKind }
  pickDate?: string
}

export interface ViewState {
  top: number
  picks?: { open: boolean; left: number }
  name?: string
  hasListEntry?: boolean
  returnTo?: 'detail' | 'screen' | 'library'
  detailView?: DetailView
}

const sections: readonly SectionKey[] = ['today', 'market', 'strategy', 'picks', 'paper', 'topic', 'factor', 'agent', 'ops']
const topicTabs: readonly TopicTab[] = ['daily', 'single', 'overall']
const marketTabs: readonly MarketTab[] = ['overview', 'watchlist', 'universe']
const strategyTabs: readonly StrategyTab[] = ['screen', 'backtest', 'library']
const agentTabs: readonly AgentTab[] = ['deep', 'quick', 'scan']
const factorTabs: readonly FactorTab[] = ['library', 'evaluate', 'mine', 'zoo', 'portfolio']

export function readAppLocation(url = new URL(window.location.href)): AppLocation {
  const params = url.searchParams
  const topicTab = topicTabs.find(key => key === params.get('tab')) ?? 'daily'
  const tab = params.get('tab')
  // Older market URLs sometimes omitted section when only a market tab was set.
  const section = sections.find(key => key === params.get('section'))
    ?? (params.has('symbol') || marketTabs.some(key => key === tab) ? 'market' : 'today')
  const symbol = params.get('symbol')?.toUpperCase()
  const validSymbol = symbol && /^[A-Z0-9]+(?:\.[A-Z0-9]+)?$/.test(symbol) ? symbol : undefined
  const isResearch = section === 'agent' && params.get('view') !== 'detail'
  const kind = params.get('kind') === 'index' ? 'index' : 'stock'
  const pickDate = params.get('pickDate')
  return {
    section,
    topicTab,
    marketTab: marketTabs.find(key => key === tab) ?? 'overview',
    strategyTab: strategyTabs.find(key => key === tab) ?? 'screen',
    agentTab: agentTabs.find(key => key === tab) ?? 'deep',
    factorTab: factorTabs.find(key => key === tab) ?? 'evaluate',
    ...(validSymbol && (isResearch ? { researchSymbol: validSymbol } : { detail: { symbol: validSymbol, kind } })),
    ...(section === 'picks' && pickDate && /^\d{4}-\d{2}-\d{2}$/.test(pickDate) ? { pickDate } : {}),
  }
}

export function appUrl(location: AppLocation) {
  const url = new URL(window.location.href)
  const params = url.searchParams
  for (const key of ['section', 'tab', 'symbol', 'kind', 'pickDate', 'view']) params.delete(key)
  if (location.section !== 'today' || location.detail) params.set('section', location.section)
  const tab = {
    topic: location.topicTab, market: location.marketTab, strategy: location.strategyTab, agent: location.agentTab,
    today: undefined, picks: undefined, paper: undefined, factor: location.factorTab, ops: undefined,
  }[location.section]
  if (tab) params.set('tab', tab)
  if (location.detail) {
    params.set('symbol', location.detail.symbol)
    if (location.detail.kind === 'index') params.set('kind', 'index')
    if (location.section === 'agent') params.set('view', 'detail')
  } else if (location.section === 'agent' && location.researchSymbol) {
    params.set('symbol', location.researchSymbol)
  }
  if (location.section === 'picks' && location.pickDate) params.set('pickDate', location.pickDate)
  return url
}

export function readViewState(): ViewState | undefined {
  return window.history.state?.personalTrading
}

export function writeLocation(mode: 'push' | 'replace', location: AppLocation, view: ViewState) {
  const state = { ...window.history.state, personalTrading: view }
  if (mode === 'push') window.history.pushState(state, '', appUrl(location))
  else window.history.replaceState(state, '', appUrl(location))
}
