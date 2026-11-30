export interface PickHorizon {
  date: string | null
  status: 'pending' | 'missing' | 'complete' | 'not_applicable'
  return_pct?: number
  excess_pct?: number
  outcome?: 'correct' | 'wrong' | 'neutral'
  reason?: string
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
  invalidation: string
  risk: string
  sources: {
    strategy_id: string
    name: string
    horizon: 'short' | 'mid' | 'long'
    one_year_excess: number
    two_year_excess: number
    matches: { field: string; op: string; value: unknown; observed: unknown }[]
  }[]
  review: {
    entry_date: string
    entry_status: 'pending' | 'missing' | 'unfillable' | 'filled'
    entry_price: number | null
    reason: string
    t1: PickHorizon
    t5: PickHorizon
  } | null
}

export interface PickBatch {
  trade_date: string
  for_date: string | null
  status: 'generated' | 'not_ready' | 'not_generated'
  reason: string
  fingerprint?: { digest: string; as_of: string } | null
  ranking_batch_id?: number | null
  gate?: { status: string } | null
  picks: PickItem[]
}

export interface PickDay extends PickBatch {
  expected_t5: string | null
  summary: {
    recommended: number
    filled: number
    unfillable: number
    unknown_entry: number
    fill_rate_pct: number | null
    t1_count: number
    t1_excess_pct: number | null
    t5_count: number
    t5_excess_pct: number | null
    t5_complete: boolean
    correct: number
    wrong: number
    neutral: number
    hit_rate_pct: number | null
    sample_insufficient: boolean
  }
}

export interface PickHistory {
  days: PickDay[]
  latest_complete: PickDay | null
  recent_summary: Pick<PickDay['summary'], 'correct' | 'wrong' | 'neutral' | 'hit_rate_pct' | 'sample_insufficient'>
}
