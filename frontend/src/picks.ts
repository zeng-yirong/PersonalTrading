export interface PickIntent {
  action: '买入' | '观察' | '放弃' | '未评估'
  priority: number
  reason: string
  invalid: string
  evidence: string[]
}

export interface PickWatchItem {
  symbol: string
  name: string
  industry: string
  rank: number | null
  close: number | null
  intent: PickIntent
}

export interface PickAgent {
  version: string
  model: string
  status: 'ok' | 'partial' | 'failed' | 'unavailable' | 'disabled'
  reason: string
  pool: number
  evaluated: number
  buy: number
  watch: number
  abandon: number
  unassessed: number
  calls: number
  prompt_tokens: number
  completion_tokens: number
  watch_list: PickWatchItem[]
  abandon_list: PickWatchItem[]
  unassessed_list: PickWatchItem[]
}

export interface PickItem {
  id: number
  symbol: string
  name: string
  industry: string
  rank: number
  close: number
  entry_low: number
  entry_high: number
  max_position_pct: number
  primary_strategy_id?: string
  invalidation: string
  risk: string
  since_return_pct?: number | null
  intent?: PickIntent
  sources: {
    strategy_id: string
    name: string
    horizon: 'short' | 'mid' | 'long'
    one_year_excess: number | null
    two_year_excess: number | null
    one_year_median_return?: number | null
    matches: { field: string; op: string; value: unknown; observed: unknown }[]
  }[]
}

export interface PickSelection {
  strategy_id?: string
  name: string
  horizon?: string
  grade: { end?: string; median_return_pct?: number }
  strategy_ids?: string[]
  strategies?: {
    strategy_id?: string
    name: string
    horizon?: string
    grade: { end?: string; median_return_pct?: number }
  }[] | null
}

export interface PickBatch {
  degraded?: string | null
  trade_date: string
  for_date: string | null
  target_is_today?: boolean
  since_as_of?: string | null
  status: 'generated' | 'not_ready' | 'not_generated'
  reason: string
  fingerprint?: {
    digest: string
    as_of: string
    selection?: PickSelection | null
  } | null
  ranking_batch_id?: number | null
  gate?: { status: string } | null
  agent?: PickAgent | null
  picks: PickItem[]
}

export interface PickHistory {
  days: PickBatch[]
}

export type PickGeneration =
  | (PickBatch & { cached?: boolean })
  | (Pick<PickBatch, 'reason' | 'picks'> & { status: 'not_ready' })
