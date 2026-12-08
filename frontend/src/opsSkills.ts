export type SkillSource = 'manifest' | 'registry' | 'paper'

export interface OpsSkill {
  id: string
  version: string
  roles: string[]
  summary: string
  source: SkillSource
  warning: string | null
  last_change: string | null
}

export interface OpsSkillDetail {
  skill: OpsSkill
  versions: Array<{
    version: string
    summary: string
    body: string
    source: SkillSource
    status: string
    parent: string | null
    reason: string | null
  }>
  history: Array<{
    key: string
    source: SkillSource
    kind: 'validation' | 'proposal' | 'release' | 'event'
    at: string
    baseline: string | null
    challenger: string | null
    state: string | null
    reason: string | null
    run_id: number | null
    metrics: {
      contexts?: number | null
      delta_per_10_slots?: number | null
      ci95?: number[] | null
      confirmation?: string | null
      pairs?: number
      changed?: number
      mean_edge_bps?: number | null
    } | null
  }>
  calls: Array<{ module: string; ref_id: number | null; version: string; created_at: string }>
}
