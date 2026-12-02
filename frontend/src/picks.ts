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

export interface PickBatch {
  trade_date: string
  for_date: string | null
  target_is_today?: boolean
  status: 'generated' | 'not_ready' | 'not_generated'
  reason: string
  fingerprint?: {
    digest: string
    as_of: string
    selection?: { name: string; grade: { end?: string; median_return_pct?: number } } | null
  } | null
  ranking_batch_id?: number | null
  gate?: { status: string } | null
  picks: PickItem[]
}

export interface PickHistory {
  days: PickBatch[]
}

export type PickGeneration = PickBatch | Pick<PickBatch, 'reason' | 'picks'> & { status: 'not_ready' }
