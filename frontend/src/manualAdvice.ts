/** Manual-account advisor API (kept separate from the shared api.ts surface). */

const BASE = '/api'

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${BASE}${path}`, {
    headers: { 'Content-Type': 'application/json', ...(init?.headers || {}) },
    ...init,
  })
  if (!response.ok) {
    if (response.status === 404) {
      throw new Error('接口不存在：后端可能还是旧进程，请重启 uvicorn 后再试')
    }
    let detail = `请求失败 (${response.status})`
    try {
      const body = await response.json()
      if (body?.detail) detail = String(body.detail)
    } catch {
      /* ignore non-JSON */
    }
    throw new Error(detail)
  }
  return response.json() as Promise<T>
}

export type RiskLevel = 'conservative' | 'balanced' | 'aggressive'

export interface ManualProfile {
  level: RiskLevel
  label: string
  version: string
  max_single_pct: number
  max_sector_pct: number
  cash_floor_pct: number
  stop_loss_pct: number
  take_profit_pct: number
  max_holding_days: number
  add_loser_ratio: number
  add_above: string
}

export interface AdviceOutcome {
  symbol: string
  action: string
  entry_price: number | null
  d1_return: number | null
  d5_return: number | null
  bench_d1: number | null
  bench_d5: number | null
  verdict: string
}

export interface AdviceAction {
  symbol: string
  name: string
  action: string
  shares: number
  price?: number
  urgency: string
  reasons: string[]
  evidence: string[]
  invalidates_if: string
  confidence: number
  adjustments: string[]
  outcome?: AdviceOutcome | null
}

export interface AdviceStats {
  total: number
  judged: number
  hit_rate: number | null
  avg_d5: number | null
  by_action: Record<string, { count: number; judged: number; correct: number; hit_rate: number | null; avg_d5: number | null }>
}

export interface Advice {
  day: string
  as_of: string
  profile: { level: string; version: string; label: string }
  market: {
    regime: string
    label: string
    reasons: string[]
    index?: Record<string, any>
    data_gaps?: string[]
  }
  portfolio: { risk: string; summary: string }
  actions: AdviceAction[]
  cash_plan: string
  data_gaps: string[]
  degraded: boolean
  degraded_reason?: string
  rules?: { portfolio?: { flags?: string[] } }
  snapshot_hash?: string
  skill?: string
}

export interface AdviceRecord {
  id: number
  day: string
  as_of: string
  risk_level: RiskLevel
  profile_version: string
  advice: Advice
  market: any
  degraded: boolean
  model: string | null
  prompt_tokens: number
  completion_tokens: number
  skill: string | null
  created_at: string
}

export const manualAdviceApi = {
  profile: () => request<ManualProfile>('/paper/manual-profile'),
  setProfile: (risk_level: RiskLevel) =>
    request<ManualProfile>('/paper/manual-profile', {
      method: 'PUT',
      body: JSON.stringify({ risk_level }),
    }),
  latest: () => request<AdviceRecord | null>('/paper/advice/latest'),
  generate: (force = false) =>
    request<AdviceRecord>('/paper/advice', {
      method: 'POST',
      body: JSON.stringify({ force }),
    }),
  history: (limit = 20) =>
    request<{ items: AdviceRecord[] }>(`/paper/advice?limit=${limit}`),
  stats: () => request<AdviceStats>('/paper/advice/stats'),
  refresh: () =>
    request<{ written: number }>('/paper/advice/refresh', {
      method: 'POST',
      body: '{}',
    }),
}
