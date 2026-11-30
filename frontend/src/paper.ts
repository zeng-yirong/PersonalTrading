export interface PaperReport {
  day?:string; next_day?:string; skill?:string; lesson?:string; note?:string;
  cash:number; total:number; daily:number|null; pnl:number; excess:number|null;
  positions:{symbol:string;name:string;shares:number;market_value:number|null}[];
  orders:{symbol:string;name:string;current:number;target:number;delta:number}[];
  fills:{symbol:string;delta:number;price:number|null;fee:number;status:string}[];
  memories?:{title:string;as_of:string;decision:string}[];
  proposal?:{status:string;rule:string;evidence:string[]}|null;
}
export interface PaperBook extends PaperReport {slot:number;name:string;error:string|null}
