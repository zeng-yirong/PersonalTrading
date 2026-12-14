import type { EvolutionProposal, PaperBook, PaperHealth, PaperJournalEntry, PaperOverview, PaperReport } from './paper'
import type {
  AgentRunSummary,
  AutoMineStatus,
  BacktestMeta,
  BacktestRequest,
  BacktestResult,
  ChartData,
  ExperienceDetail,
  ExperienceEvaluation,
  ExperienceItem,
  ExperienceStats,
  FactorMeta,
  FactorPortfolioRequest,
  FactorPortfolioResult,
  FactorRequest,
  FactorZooItem,
  GovernanceResponse,
  MiningJob,
  MiningJobDetail,
  QualifiedCandidate,
  FactorRunDetail,
  FactorRunResult,
  FactorRunSummary,
  Fundamentals,
  IntradayData,
  MarketOverview,
  MemoryItem,
  MemoryStats,
  Meta,
  OpsFingerprint,
  OpsHealth,
  PresetBatch,
  StrategyList,
  StrategyRecommendation,
  StrategyScanResult,
  StrategyMetrics,
  StrategyRow,
  PresetPayload,
  OpsRepair,
  OpsKind,
  OpsLedger,
  OpsReviewRefresh,
  OpsChain,
  OpsReviews,
  OpsSummary,
  OpsUsage,
  OverallGate,
  OverallReport,
  OverallReportSummary,
  OverallScan,
  DailyReport,
  DailyToday,
  Quote,
  QuickDiagnosis,
  QuickReviewStats,
  QuickScanResult,
  ResearchNote,
  ResearchCommentary,
  ResearchResponse,
  ScreenField,
  ScreenQueryPayload,
  ScreenResult,
  SearchResult,
  StockDetailData,
  StockHistory,
  StockPeriod,
  StockRange,
  TopicContext,
  TopicMeta,
  TopicReport,
  TopicReportDetail,
  TopicReportSummary,
  TopicToday,
  TopicWatchReview,
  UniverseAsset,
  UniverseResponse,
  WatchlistItem,
  WatchlistMetric,
} from './types'
import type { PickBatch, PickGeneration, PickHistory } from './picks'
import type { OpsSkill, OpsSkillDetail } from './opsSkills'
const BASE = '/api'

export const picksApi = {
  current: () => request<PickBatch | null>('/picks'),
  history: () => request<PickHistory>('/picks/history'),
  generate: (force = false) => request<PickGeneration>(`/picks/generate?force=${force}`, { method: 'POST' }),
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${BASE}${path}`, {
    headers: { 'Content-Type': 'application/json', ...(init?.headers || {}) },
    ...init,
  })
  if (!response.ok) {
    let detail = `请求失败 (${response.status})`
    try {
      const body = await response.json()
      if (body?.detail) detail = String(body.detail)
    } catch {
      /* ignore non-JSON errors */
    }
    throw new Error(detail)
  }
  return response.json() as Promise<T>
}

export const api = {
  backtestCommentary: (result: BacktestResult) =>
    request<ResearchCommentary>('/backtest/commentary', {
      method: 'POST',
      body: JSON.stringify({
        title: result.title.slice(0, 250),
        metrics: {
          periods: result.metrics.periods,
          excess_cagr_pct: result.benchmark_endpoints === true ? result.metrics.excess_cagr_pct : null,
          max_drawdown_pct: result.metrics.max_drawdown_pct,
          hit_rate_pct: result.benchmark_endpoints === true ? result.metrics.hit_rate_pct : null,
        },
      }),
    }),
  factorCommentary: (runId: number, name: string) =>
    request<ResearchCommentary>(`/factors/runs/${runId}/commentary?${new URLSearchParams({ name })}`, { method: 'POST' }),
  reviewCommentary: () => request<ResearchCommentary>('/ledger/review/commentary', { method: 'POST' }),

  meta: () => request<Meta>('/meta'),

  watchlist: () => request<WatchlistItem[]>('/watchlist'),
  watchlistMetrics: () => request<WatchlistMetric[]>('/watchlist/metrics'),
  addWatchlist: (symbol: string, name?: string) =>
    request<WatchlistItem>('/watchlist', {
      method: 'POST',
      body: JSON.stringify({ symbol, name }),
    }),
  removeWatchlist: (symbol: string) =>
    request<{ ok: boolean; symbol: string }>(`/watchlist/${symbol}`, { method: 'DELETE' }),

  search: (query: string) =>
    request<SearchResult[]>(`/search?q=${encodeURIComponent(query)}`),

  quote: (symbol: string) => request<Quote>(`/stocks/${symbol}/quote`),
  chart: (symbol: string, period: string, limit = 250) =>
    request<ChartData>(`/stocks/${symbol}/chart?period=${period}&limit=${limit}`),
  fundamentals: (symbol: string) => request<Fundamentals>(`/stocks/${symbol}/fundamentals`),

  marketOverview: () => request<MarketOverview>('/market/overview'),
  stockDetail: (symbol: string) =>
    request<StockDetailData>(`/stocks/${encodeURIComponent(symbol)}/detail`),
  stockIntraday: (symbol: string) =>
    request<IntradayData>(`/stocks/${encodeURIComponent(symbol)}/intraday`),
  stockHistory: (symbol: string, range: StockRange, period: StockPeriod = 'day') =>
    request<StockHistory>(
      `/stocks/${encodeURIComponent(symbol)}/history?range=${encodeURIComponent(range)}&period=${encodeURIComponent(period)}`,
    ),

  research: (symbol: string) =>
    request<ResearchResponse>(`/stocks/${symbol}/research`, { method: 'POST', body: '{}' }),
  notes: (symbol: string) => request<ResearchNote[]>(`/research-notes?symbol=${symbol}`),

  quickDiagnose: (symbol: string) =>
    request<QuickDiagnosis>(`/quick/${encodeURIComponent(symbol)}`, {
      method: 'POST',
      body: '{}',
    }),
  quickWatchlist: (limit = 50) =>
    request<QuickScanResult>(`/quick/watchlist?limit=${limit}`),
  quickReview: () =>
    request<QuickReviewStats>('/quick/review', { method: 'POST', body: '{}' }),
  quickReviewStats: () => request<QuickReviewStats>('/quick/review'),
  quickHistory: (symbol: string) =>
    request<{ count: number; rows: any[] }>(`/quick/${encodeURIComponent(symbol)}/history`),

  agentStatus: () =>
    request<{
      llm_available: boolean
      reason: string
      model: string
      debate_rounds: number
      panel_ready: boolean
    }>('/agents/status'),
  agentRuns: (symbol: string) =>
    request<{ count: number; runs: AgentRunSummary[] }>(
      `/agents/runs?symbol=${encodeURIComponent(symbol)}&limit=10`,
    ),
  agentRun: (id: number) => request<AgentRunSummary>(`/agents/runs/${id}`),
  agentStreamUrl: (symbol: string, rounds: number) =>
    `${BASE}/agents/analyze/${encodeURIComponent(symbol)}?rounds=${rounds}`,

  screenerFields: () =>
    request<{ count: number; fields: ScreenField[] }>('/screener/fields'),
  screenerMeta: () =>
    request<{ as_of: string; symbols: number; cached: boolean }>('/screener/meta'),
  screenerPresets: () => request<PresetPayload>('/backtest/presets'),
  strategies: (status = '') =>
    request<StrategyList>(`/strategies${status ? `?status=${status}` : ''}`),
  strategyDetail: (id: string) =>
    request<StrategyRow & { recommended: StrategyRecommendation }>(
      `/strategies/${encodeURIComponent(id)}`,
    ),
  strategyCreate: (payload: {
    name: string
    query: ScreenQueryPayload
    horizon: string
    invalidation: string
    notes?: string
  }) =>
    request<StrategyRow>("/strategies", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  strategyFullBacktest: (limit = 10) =>
    request<{ job_id: string; status: string }>(
      `/strategies/full-backtest?limit=${limit}`,
      { method: "POST", body: "{}" },
    ),
  strategyJob: (jobId: string) =>
    request<{
      id: string
      status: "running" | "done" | "failed"
      result?: {
        batch_id?: number
        rows: number
        refreshed: number
        graded: number
        failed: Array<{ id: string; error: string }>
        presets: Array<{ id: string; label: string; total_return_pct?: number | null }>
        source: string
      }
      error?: string
    }>(`/strategies/full-backtest/${jobId}`),
  strategyScan: (id: string) =>
    request<StrategyScanResult>(`/strategies/${encodeURIComponent(id)}/scan`, {
      method: 'POST',
      body: '{}',
    }),
  strategyStatus: (id: string, status: string, reason = '') =>
    request<StrategyRow>(`/strategies/${encodeURIComponent(id)}/status`, {
      method: 'POST',
      body: JSON.stringify({ status, reason }),
    }),
  strategyClone: (id: string) =>
    request<StrategyRow>(`/strategies/${encodeURIComponent(id)}/clone`, {
      method: 'POST',
      body: '{}',
    }),
  strategyRun: (id: string) =>
    request<{ strategy: StrategyRow; metrics: StrategyMetrics }>(
      `/strategies/${encodeURIComponent(id)}/run`,
      { method: 'POST', body: '{}' },
    ),
  presetsRun: (rebalance = 20, topN = 10) =>
    request<PresetBatch>(`/backtest/presets/run?rebalance=${rebalance}&top_n=${topN}`, {
      method: 'POST',
      body: '{}',
    }),
  screenerAsk: (text: string, limit = 30) =>
    request<ScreenResult>('/screener/ask', {
      method: 'POST',
      body: JSON.stringify({ text, limit }),
    }),
  screenerPresetRun: (id: string) =>
    request<ScreenResult>(`/screener/presets/${encodeURIComponent(id)}/run`, { method: 'POST' }),
  screenerRun: (query: ScreenQueryPayload) =>
    request<ScreenResult>('/screener/run', {
      method: 'POST',
      body: JSON.stringify(query),
    }),

  backtestMeta: () => request<BacktestMeta>('/backtest/meta'),
  backtestRun: (payload: BacktestRequest) =>
    request<BacktestResult>('/backtest/run', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  factorLibrary: () => request<FactorMeta>('/factors/library'),
  factorRun: (payload: FactorRequest) =>
    request<FactorRunResult>('/factors/run', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  factorRuns: (limit = 5) =>
    request<{ count: number; runs: FactorRunSummary[] }>(`/factors/runs?limit=${limit}`),
  factorRunDetail: (id: number) => request<FactorRunDetail>(`/factors/runs/${id}`),

  factorZoo: (status = '') =>
    request<{ count: number; factors: FactorZooItem[]; summary: Record<string, number> }>(
      `/factors/zoo${status ? `?status=${encodeURIComponent(status)}` : ''}`,
    ),
  factorZooDetail: (name: string) => request<FactorZooItem & Record<string, unknown>>(
    `/factors/zoo/${encodeURIComponent(name)}`,
  ),
  factorGovernance: () => request<GovernanceResponse>('/factors/governance'),
  factorGovernanceReview: () =>
    request<Record<string, unknown>>('/factors/governance/review', { method: 'POST' }),
  factorGovernanceUpdate: (
    name: string,
    payload: { status?: string; note?: string; owner?: string },
  ) =>
    request<Record<string, unknown>>(`/factors/governance/${encodeURIComponent(name)}`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  factorNote: (name: string, note: string) =>
    request<Record<string, unknown>>(`/factors/zoo/${encodeURIComponent(name)}/note`, {
      method: 'POST',
      body: JSON.stringify({ note }),
    }),
  factorPromote: (name: string, status: string) =>
    request<{ name: string; status: string }>(`/factors/zoo/${encodeURIComponent(name)}/promote`, {
      method: 'POST',
      body: JSON.stringify({ status, reason: 'frontend promote' }),
    }),
  factorWatch: (name: string, rebalance?: number, topN = 30) =>
    request<Record<string, unknown>>(`/factors/zoo/${encodeURIComponent(name)}/watch`, {
      method: 'POST',
      body: JSON.stringify({
        ...(rebalance === undefined ? {} : { rebalance }),
        top_n: topN,
      }),
    }),
  factorMine: (payload: Record<string, unknown>) =>
    request<{ job_id: number; status: string; batch: string }>('/factors/mine', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  factorMineJobs: (limit = 20) =>
    request<{ count: number; jobs: MiningJob[] }>(`/factors/mine?limit=${limit}`),
  factorMineJob: (id: number) => request<MiningJobDetail>(`/factors/mine/${id}`),
  factorQualifiedPool: (limit = 100) =>
    request<{ count: number; candidates: QualifiedCandidate[] }>(`/factors/qualified?limit=${limit}`),
  factorPromoteQualified: (formulaHash: string) =>
    request<Record<string, unknown>>(`/factors/qualified/${formulaHash}/promote`, { method: 'POST' }),
  factorAutoPromoteQualified: (limit = 10) =>
    request<Record<string, unknown>>(`/factors/qualified/auto-promote?limit=${limit}`, {
      method: 'POST',
    }),
  factorAutoMineStatus: () => request<AutoMineStatus>('/factors/auto-mine/status'),
  factorAutoMineRun: (mode: 'daily' | 'weekly') =>
    request<Record<string, unknown>>(`/factors/auto-mine/run?mode=${mode}`, { method: 'POST' }),
  factorAutoMineConfig: (enabled: boolean) =>
    request<AutoMineStatus>(`/factors/auto-mine/config?enabled=${enabled}`, { method: 'POST' }),
  factorReview: () => request<Record<string, unknown>>('/factors/review', { method: 'POST' }),
  factorManageAll: () => request<Record<string, unknown>>('/factors/manage-all', { method: 'POST' }),
  factorPortfolio: (payload: FactorPortfolioRequest) =>
    request<FactorPortfolioResult>('/factors/portfolio/backtest', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  topicMeta: () => request<TopicMeta>('/topics/meta'),
  topicToday: () => request<TopicToday>('/topics/today'),
  topicTodayRun: (force = false) =>
    request<TopicToday>('/topics/today', {
      method: 'POST',
      body: JSON.stringify({ force }),
    }),
  topicContext: (topic: string) =>
    request<TopicContext>(`/topics/context?topic=${encodeURIComponent(topic)}`),
  topicResearch: (topic: string, model = '', sourceRunId?: number, force = false) =>
    request<TopicReport>('/topics/research', {
      method: 'POST',
      body: JSON.stringify({ topic, model, source_run_id: sourceRunId, force }),
    }),
  topicStreamUrl: (topic: string, model = '', sourceRunId?: number, force = false) =>
    `${BASE}/topics/research/stream?topic=${encodeURIComponent(topic)}`
    + `&model=${encodeURIComponent(model)}`
    + (sourceRunId ? `&source_run_id=${sourceRunId}` : '')
    + (force ? '&force=true' : ''),
  topicReports: (limit = 20) =>
    request<{ count: number; reports: TopicReportSummary[] }>(
      `/topics/reports?limit=${limit}`,
    ),
  topicReport: (id: number) => request<TopicReportDetail>(`/topics/reports/${id}`),
  topicReview: (id: number) =>
    request<TopicWatchReview>(`/topics/reports/${id}/review`),
  overallContext: () => request<OverallScan>('/research/overall/context'),
  overallGate: (refresh = false) =>
    request<OverallGate>(`/research/gate/latest?refresh=${refresh ? 'true' : 'false'}`),
  overallGateHistory: (limit = 5, review = false) =>
    request<{ count: number; gates: OverallGate[] }>(
      `/research/gate/history?limit=${limit}&review=${review ? 'true' : 'false'}`,
    ),
  overallGateCheck: (kind: string, key: string, action = 'buy') =>
    request<Record<string, any>>('/research/gate/check', {
      method: 'POST',
      body: JSON.stringify({ kind, key, action }),
    }),
  overallStreamUrl: (force = false) =>
    `${BASE}/research/overall/stream${force ? '?force=true' : ''}`,
  overallReports: (limit = 10) =>
    request<{ count: number; reports: OverallReportSummary[] }>(
      `/research/overall/reports?limit=${limit}`,
    ),
  overallReport: (id: number) =>
    request<OverallReport>(`/research/overall/reports/${id}`),
  dailyToday: () => request<DailyToday>('/daily/today'),
  dailyGenerate: (force = false) =>
    request<DailyReport>('/daily/today', {
      method: 'POST',
      body: JSON.stringify({ force }),
    }),
  dailyStreamUrl: (force = false) =>
    `${BASE}/daily/stream${force ? '?force=true' : ''}`,
  dailyReports: (limit = 12) =>
    request<{ count: number; reports: any[] }>(`/daily/reports?limit=${limit}`),
  dailyReport: (id: number) => request<DailyReport>(`/daily/reports/${id}`),

  paperSummary: () => request<any>('/paper/summary'),
  paperBooks: () => request<{ books: PaperBook[] }>('/paper/books'),
  paperAgents: () => request<PaperOverview>('/paper/agents'),
  paperHealth: () => request<PaperHealth>('/paper/health'),
  evolutionProposals: () =>
    request<{ proposals: EvolutionProposal[] }>('/evolution/proposals'),
  paperCatchup: () =>
    request<{ ok: boolean; skipped?: boolean; reason?: string }>('/paper/catchup', {
      method: 'POST',
      body: '{}',
    }),
  paperJournal: (slot: number) =>
    request<{ journal: PaperJournalEntry[] }>(`/paper/books/${slot}/journal`),
  paperAdapt: (dryRun = true) =>
    request<any>('/paper/adapt', { method: 'POST', body: JSON.stringify({ dry_run: dryRun }) }),
  paperHistory: (slot: number) => request<PaperReport[]>(`/paper/books/${slot}/history`),
  paperIntent: (day:string, slot=1) => request<import('./paper').IntentTrace>(`/paper/intent-pilot/${encodeURIComponent(day)}?slot=${slot}`),
  paperSkillEvolution: () => request<import('./paper').PaperSkillEvolution>('/paper/skill-evolution'),
  paperSkillRollback: (id:number, reason:string) =>
    request<import('./paper').PaperSkillEvolution>(`/paper/skill-evolution/${id}/rollback`, {method:'POST', body:JSON.stringify({reason})}),
  paperClose: () => request<{ day: string; errors: string[]; warnings?: string[] }>('/paper/books/review', {method:'POST'}),
  paperTrade: (symbol: string, side: string, shares: number) =>
    request<{trade_date:string;price:number;fee:number}>('/paper/trade', {method:'POST', body:JSON.stringify({symbol,side,shares})}),
  paperPositions: () => request<{ count: number; positions: any[] }>('/paper/positions'),
  paperNav: () => request<{ count: number; series: any[] }>('/paper/nav'),
  paperTrades: (limit = 50) => request<{ count: number; trades: any[] }>(`/paper/trades?limit=${limit}`),
  paperReviews: (limit = 20) =>
    request<{ count: number; reviews: any[] }>(`/paper/reviews?limit=${limit}`),
  paperReviewStats: () => request<any>('/paper/review/stats'),
  paperRefreshReviews: () =>
    request<any>('/paper/review/refresh', { method: 'POST', body: '{}' }),

  opsLedger: (limit = 20, kind: OpsKind | '' = '') =>
    request<OpsLedger>(
      `/ledger?limit=${limit}${kind ? `&kind=${encodeURIComponent(kind)}` : ''}`,
    ),
  opsSummary: () => request<OpsSummary>('/ledger/summary'),
  opsChain: (runId: number) =>
    request<OpsChain>(`/ledger/chain/${encodeURIComponent(String(runId))}`),
  opsReview: () => request<OpsReviews>('/ledger/review'),
  opsReviewRefresh: (limit = 200) =>
    request<OpsReviewRefresh>(`/ledger/review/refresh?limit=${limit}`, {
      method: 'POST',
      body: '{}',
    }),
  opsUsage: (days = 14) => request<OpsUsage>(`/usage?days=${days}`),
  opsHealth: () => request<OpsHealth>('/data/health'),
  opsSkills: () => request<OpsSkill[]>('/ops/skills'),
  opsSkillDetail: (id: string) => request<OpsSkillDetail>(`/ops/skills/${encodeURIComponent(id)}`),
  memory: (params: { symbol?: string; q?: string; asOf?: string; limit?: number } = {}) => {
    const query = new URLSearchParams()
    if (params.symbol) query.set('symbol', params.symbol)
    if (params.q) query.set('q', params.q)
    if (params.asOf) query.set('as_of', params.asOf)
    if (params.limit) query.set('limit', String(params.limit))
    return request<MemoryItem[]>(`/memory?${query.toString()}`)
  },
  memoryStats: () => request<MemoryStats>('/memory/stats'),
  memoryRebuild: () => request<{ indexed: number }>('/memory/rebuild', { method: 'POST' }),

  experiences: (params: { status?: string; scope?: string; q?: string; limit?: number } = {}) => {
    const query = new URLSearchParams()
    if (params.status) query.set('status', params.status)
    if (params.scope) query.set('scope', params.scope)
    if (params.q) query.set('q', params.q)
    if (params.limit) query.set('limit', String(params.limit))
    return request<ExperienceItem[]>(`/experiences?${query.toString()}`)
  },
  experienceStats: () => request<ExperienceStats>('/experiences/stats'),
  experienceExtract: () => request<{ created: number; merged: number; skipped: number; reconciled?: number }>('/experiences/extract', { method: 'POST' }),
  experienceFeedback: () => request<{ judged: number; hits: number; misses: number; retired: number }>('/experiences/feedback', { method: 'POST' }),
  experienceDetail: (id: number) => request<ExperienceDetail>(`/experiences/${id}`),
  experienceEvaluation: () => request<ExperienceEvaluation>('/experiences/evaluation'),
  experienceStatus: (id: number, status: string, reason: string) =>
    request<ExperienceItem>(`/experiences/${id}/status`, {
      method: 'POST',
      body: JSON.stringify({ status, reason }),
    }),
  experienceGraduate: (id: number, target: string, reason: string) =>
    request<ExperienceItem>(`/experiences/${id}/graduate`, {
      method: 'POST',
      body: JSON.stringify({ target, reason }),
    }),
  opsRepair: (dataset: string, days = 5) =>
    request<OpsRepair>(
      `/data/repair?dataset=${encodeURIComponent(dataset)}&days=${days}`,
      { method: 'POST', body: '{}' },
    ),
  indexDetail: (code: string) =>
    request<StockDetailData>(`/index/${encodeURIComponent(code)}/detail`),
  indexHistory: (code: string, range: StockRange, period: StockPeriod = 'day') =>
    request<StockHistory>(
      `/index/${encodeURIComponent(code)}/history?range=${encodeURIComponent(range)}&period=${encodeURIComponent(period)}`,
    ),
  universeList: (
    asset: UniverseAsset,
    params: { q?: string; sort?: string; order?: string; page?: number; page_size?: number } = {},
  ) => {
    const search = new URLSearchParams({ asset })
    if (params.q) search.set('q', params.q)
    if (params.sort) search.set('sort', params.sort)
    if (params.order) search.set('order', params.order)
    if (params.page) search.set('page', String(params.page))
    if (params.page_size) search.set('page_size', String(params.page_size))
    return request<UniverseResponse>(`/market/universe/list?${search.toString()}`)
  },
  opsFingerprint: () => request<OpsFingerprint>('/data/fingerprint'),
}
