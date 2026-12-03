// Account identity follows the permanent slot, never the active policy.
const agentNames: Record<number, string> = {1:'短线 Agent', 3:'中线 Agent', 5:'长线 Agent'}
export const tradingAgentName = (slot:number) => agentNames[slot] ?? `交易 Agent ${slot}`

export interface PaperReport {
  day?:string; next_day?:string; skill?:string; lesson?:string; note?:string;
  cash:number; total:number; daily:number|null; pnl:number; excess:number|null;
  positions:{symbol:string;name:string;shares:number;market_value:number|null}[];
  orders:{symbol:string;name:string;current:number;target:number;delta:number;reason?:string|null}[];
  intent_actions?:Record<string,string>|null;
  intent?:{version?:string;model?:string;late?:boolean;assessed?:number;requested?:number;error?:string|null}|null;
  fills:{symbol:string;delta:number;price:number|null;fee:number;status:string;target?:number;actual_pct?:number}[];
  risk?:{cap_pct:number|null;allow_add:boolean;state:string;version?:string;applied?:boolean;gate_status?:string;reasons?:string[]};
  adjustments?:{symbol:string;ratio:number;units:number}[];
  memories?:{title:string;as_of:string;decision:string}[];
  execution?:{cash_shortage_days:number;note:string}|null;
  policy_id?:number|null; policy_version?:number|null; horizon?:string|null; label?:string|null;
}
export interface PaperBook extends PaperReport {
  slot:number; name:string; error:string|null;
  version?:number|null; policy_id?:number|null;
}
export interface PaperAgent {
  slot:number; name:string; version:number|null; strategy_id:string|null;
  horizon:string; label:string; since:string|null; days:number;
  style?:string|null; thesis?:string|null; invalidation?:string|null; focus?:string|null;
  risk_budget_pct?:number|null; max_weight_pct?:number|null;
  rebalance_offset?:number|null; top_n?:number|null;
  stop_loss_pct?:number|null; take_profit_pct?:number|null;
  max_holding_days?:number|null; sector_cap_pct?:number|null; min_amount?:number|null;
  total_return_pct:number; excess_pct:number|null; max_drawdown_pct:number;
  trades:number; changes:number; policy_only_pct:number;
}
export interface PaperPair {
  a:number; b:number; n:number;
  mean_diff_pct:number|null; low_pct:number|null; high_pct:number|null;
  annualised_diff_pct:number|null; t:number|null; p:number|null; designed:boolean;
}
export interface PaperShadow {
  slot:number; kind:string; name:string; shadow_version:number; since:string; days:number;
  active_vs_shadow_pct:number; daily_mean_pct:number|null;
}
export interface PaperHealth {
  waiting_first_close?:boolean;
  day:string|null; closed:boolean; last_review:string|null; recorded:Record<string,string|null>;
  missing:number[]; errors:Record<string,string>; can_catchup:boolean;
  state:{running:boolean; last_attempt:string|null; last_ok:string|null; last_error:string|null};
}
export interface PaperOverview {agents:PaperAgent[]; pairs:PaperPair[]; shadows:PaperShadow[]}
export interface EvolutionProposal {
  id:number; source:string; scope:string; target:string; target_key:string|null;
  slot:number|null; payload:Record<string,any>; rationale:string; status:string;
  policy_id:number|null; created_at:string; promoted_at:string|null;
  rolled_back_at:string|null; rollback_reason:string|null;
}
export interface PaperJournalEntry {
  id:number; slot:number; day:string; trigger:string; decision:string; reason:string;
  from_policy:number|null; to_policy:number|null; decided_by:string;
}
export interface IntentTrace {
  status:'absent'|'pending'|'complete'; next_day?:string; version?:string; model?:string; replay_ok?:boolean;
  policy_name?:string; policy_version?:number; limit_pct?:number; evaluated?:number;
  risk?:{cap_pct:number|null;allow_add:boolean;version?:string;gate_status?:string|null;reasons?:string[]};
  rows?:{symbol:string;name:string;rank:number|null;target:number;current:number;delta:number;
    reason:string;intent:{action:string;priority:number;reason:string;invalid:string;evidence:string[]};
    evidence:Record<string,unknown>;execution:string;fill?:{actual_pct:number;fee:number;price:number|null}|null}[];
}
export interface PaperSkillEvolution {
  active: string
  proposals: {
    id: number; version: string; parent: string; status: string; day: string
    evidence: {report_id: number; slot: number; hold_return_pct: number}[]
    gate: {pairs: number; changed: number; mean_edge_bps: number|null; worst_edge_bps: number|null}
  }[]
  releases: {id: number; proposal_id: number; at: string; action: string; detail: string}[]
}
