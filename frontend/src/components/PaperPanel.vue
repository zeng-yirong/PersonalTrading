<script setup lang="ts">
import {computed, onMounted, ref, watch} from 'vue'
import {api} from '../api'
import type {EvolutionProposal, PaperBook, PaperHealth, PaperJournalEntry, PaperOverview, PaperReport} from '../paper'
import type {StockContextPayload} from '../types'
import ManualPaperDetails from './ManualPaperDetails.vue'
const emit=defineEmits<{(e:'select',symbol:string):void;(e:'context',p:StockContextPayload):void}>()
const books=ref<PaperBook[]>([]), overview=ref<PaperOverview|null>(null), journal=ref<PaperJournalEntry[]>([]), health=ref<PaperHealth|null>(null), proposals=ref<EvolutionProposal[]>([])
const slot=ref(0), tab=ref('持仓与计划'), busy=ref(false), error=ref(''), message=ref('')
const history=ref<PaperReport[]>([]), date=ref(''), historyError=ref(''), symbol=ref(''), shares=ref(100), side=ref('buy')
const book=computed(()=>books.value.find(b=>b.slot===slot.value)), report=computed(()=>history.value.find(h=>h.day===date.value))
const detailRows=computed(()=>{
 const b=book.value;if(!b)return []
 const ids=new Set([...b.positions.map(p=>p.symbol),...b.orders.map(o=>o.symbol)])
 return [...ids].map(symbol=>{const p=b.positions.find(x=>x.symbol===symbol),o=b.orders.find(x=>x.symbol===symbol); return {symbol,name:(p||o)?.name,shares:p?.shares||0,current:b.total?100*(p?.market_value||0)/b.total:0,target:o?.target,delta:o?.delta,reason:o?.reason}})
})
const num=(v:number|null|undefined,d=2)=>v==null?'—':v.toLocaleString('zh-CN',{maximumFractionDigits:d})
const pct=(v:number|null|undefined)=>v==null?'—':`${num(v)}%`
const signed=(v:number|null|undefined)=>v==null?'—':`${v>0?'+':''}${num(v)}%`
const yi=(v:number|null|undefined)=>v==null?'—':`${num(v/1e8,1)} 亿`
const action=(n:number|undefined)=>n==null?'—':n===0?'维持':`${n>0?'买入':'卖出'} ${num(Math.abs(n),0)} 股`
const decisionLabel:Record<string,string>={keep:'保持',tune:'调参',rotate:'轮换',derisk:'降仓',revert:'回滚',reject:'否决',blocked:'冷却'}
const proposalStatus:Record<string,string>={candidate:'候选（待验证）',validated:'已验证',promoted:'已生效',rejected:'已否决',rolled_back:'已回滚'}
let ticket=0
async function loadHistory(){const id=++ticket; history.value=[];date.value='';historyError.value='';try{const h=await api.paperHistory(slot.value);if(id===ticket){history.value=h;date.value=h[0]?.day||''}}catch(e){if(id===ticket) historyError.value=String(e)}}
async function loadJournal(){journal.value=[];if(slot.value)try{journal.value=(await api.paperJournal(slot.value)).journal}catch{journal.value=[]}}
async function refresh(){books.value=(await api.paperBooks()).books;overview.value=await api.paperAgents();health.value=await api.paperHealth();proposals.value=(await api.evolutionProposals()).proposals;await loadHistory();await loadJournal()}
async function perform(fn:()=>Promise<void>){if(busy.value)return;busy.value=true;error.value='';message.value='';try{await fn()}catch(e){error.value=String(e)}finally{busy.value=false}}
async function catchUp(){await perform(async()=>{const r=await api.paperCatchup();message.value=r.ok?(r.skipped?`无需补跑：${r.reason||''}`:'补跑完成'):`补跑未完成：${r.reason||''}`;await refresh()})}
async function closeDay(){await perform(async()=>{const r=await api.paperClose();if(r.errors.length)error.value=r.errors.join('；');else message.value=`${r.day} 复盘已完成`;await refresh()})}
async function trade(){const code=symbol.value.trim();if(!/^\d{6}$/.test(code)||!Number.isInteger(shares.value)||shares.value<=0){error.value='请输入六位证券代码和正整数股数';return}if(!window.confirm(`确认模拟${side.value==='buy'?'买入':'卖出'} ${code} ${shares.value} 股？按本地面板最新收盘价成交。`))return;await perform(async()=>{const r=await api.paperTrade(code,side.value,shares.value);message.value=`${r.trade_date} 已成交，价格 ${r.price}，费用 ${r.fee} 元`;await refresh()})}
watch(slot,()=>{tab.value='持仓与计划';void loadHistory();void loadJournal()});onMounted(()=>perform(refresh))
</script>
<template>
<section class="panel card books">
<header>
<div><h3>模拟持仓</h3><small>一个手动账户 · 五个自主 Agent（2 短线 / 2 中线 / 1 长线，全自动自适应）</small>
</div>
<div><button class="btn ghost" :disabled="busy" @click="perform(refresh)">刷新</button> <button class="btn" :disabled="busy" @click="closeDay">{{busy?'处理中…':'运行收盘复盘'}}</button>
</div>
</header>
<p v-if="error" class="error-bar" role="alert">{{error}}</p>
<p v-if="message" role="status">{{message}}</p>
<div v-if="health" class="health" role="status">
  <span :class="{ok: health.closed && !health.missing.length, warn: health.closed && health.missing.length}">
    数据日 {{health.day||'—'}} · 复盘至 {{health.last_review||'—'}}
    <template v-if="!health.closed">（未收盘，收盘后再补）</template>
    <template v-else-if="health.missing.length"> · 缺 {{health.missing.join('、')}} 号组合</template>
    <template v-else> · 当日已记账</template>
  </span>
  <span v-if="health.state.last_error" class="err">上次失败：{{health.state.last_error}}</span>
  <button class="btn ghost" :disabled="busy || !health.can_catchup" @click="catchUp">补跑</button>
</div>
<div class="screen-table-wrap">
<table class="screen-table">
<thead>
<tr><th>组合 / 策略</th><th>周期</th><th>仓位</th><th>总资产</th><th>当日收益</th><th>累计收益</th><th>超额 · 沪深300</th><th>次日计划</th>
</tr>
</thead>
<tbody>
<tr v-for="b in books" :key="b.slot" :class="{selected:b.slot===slot}" @click="slot=b.slot"><td><button class="pick" @click="slot=b.slot">{{b.slot?`0${b.slot} · `:''}}{{b.name}}<em v-if="b.version"> v{{b.version }}</em></button></td><td>{{b.label||'—'}}</td><td>{{pct(b.total?100*(1-b.cash/b.total):0)}}</td><td>{{num(b.total,0)}}</td><td>{{signed(b.daily)}}</td><td>{{signed(b.pnl)}}</td><td>{{signed(b.excess)}}</td><td>{{b.error?'复盘失败':b.note||(b.slot?'尚未复盘':'手动操作')}}</td>
</tr>
</tbody>
</table>
</div>
<details v-if="overview" class="compare" open>
<summary>Agent 统计差异 · 同周期配对（1v2 短线 / 3v4 中线）</summary>
<div class="screen-table-wrap">
<table class="screen-table">
<thead><tr><th>Agent</th><th>周期</th><th>风格</th><th>版本</th><th>天数</th><th>累计</th><th>超额</th><th>回撤</th><th>成交</th><th>改策略</th></tr></thead>
<tbody>
<tr v-for="a in overview.agents" :key="a.slot"><td :title="a.thesis||''">{{a.slot}} · {{a.name}}</td><td>{{a.label}}</td><td :title="a.thesis||''">{{a.style||'—'}}</td><td>v{{a.version??'—'}}</td><td>{{a.days}}</td><td>{{signed(a.total_return_pct)}}</td><td>{{signed(a.excess_pct)}}</td><td>{{pct(a.max_drawdown_pct)}}</td><td>{{a.trades}}</td><td>{{a.changes}}</td></tr>
</tbody>
</table>
</div>
<div class="profiles">
<p v-for="a in overview.agents" :key="`p-${a.slot}`"><b>0{{a.slot}} {{a.style}}</b>：{{a.thesis}}<small>持仓 {{a.top_n??'—'}} 只 · 单票 ≤{{a.max_weight_pct??'—'}}% · 行业 ≤{{a.sector_cap_pct??'—'}}% · 成交额 ≥{{yi(a.min_amount)}} · 止损 {{a.stop_loss_pct?`-${a.stop_loss_pct}%`:'关'}}<template v-if="a.take_profit_pct"> · 止盈 +{{a.take_profit_pct}}%</template> · 最长 {{a.max_holding_days??'—'}} 日 · 风险预算 {{a.risk_budget_pct??'—'}}% · 错峰 {{a.rebalance_offset??0}} 日 · 看{{a.focus||'—'}} · 失效：{{a.invalidation}}</small></p>
</div>
<div class="screen-table-wrap">
<table class="screen-table">
<thead><tr><th>配对</th><th>样本</th><th>日均差</th><th>年化差</th><th>95% 区间</th><th>t</th><th>p</th></tr></thead>
<tbody>
<tr v-for="p in overview.pairs" :key="`${p.a}-${p.b}`" :class="{designed:p.designed}"><td>{{p.a}} vs {{p.b}}{{p.designed?' · 设计配对':''}}</td><td>{{p.n}}</td><td>{{signed(p.mean_diff_pct)}}</td><td>{{signed(p.annualised_diff_pct)}}</td><td>{{p.low_pct==null?'—':`${num(p.low_pct)}% ~ ${num(p.high_pct)}%`}}</td><td>{{p.t??'—'}}</td><td>{{p.p??'—'}}</td></tr>
</tbody>
</table>
</div>
<div v-if="overview.shadows.length" class="screen-table-wrap">
<table class="screen-table">
<thead><tr><th>对照</th><th>版本</th><th>起点</th><th>天数</th><th>主动 − 对照</th></tr></thead>
<tbody>
<tr v-for="s in overview.shadows" :key="`${s.slot}-${s.shadow_version}`"><td>{{s.slot}} · {{s.kind==='static_twin'?'静态对照（不改策略）':'影子（被替换版本）'}}</td><td>v{{s.shadow_version}}</td><td>{{s.since}}</td><td>{{s.days}}</td><td>{{signed(s.active_vs_shadow_pct)}}</td></tr>
</tbody>
</table>
</div>
<small>静态对照从建账版本冻结，回答“不改策略会怎样”；影子是被替换掉的上一版。p 值按日收益配对差的近似正态计算，样本少时只看方向与区间，不要当显著性证明。</small>
</details>
<details v-if="proposals.length" class="compare">
<summary>进化提案 · paper 经验 → 模块改动（自动验证，可回滚）</summary>
<div class="screen-table-wrap">
<table class="screen-table">
<thead><tr><th>提案</th><th>目标</th><th>账本</th><th>状态</th><th>理由 / 证据</th></tr></thead>
<tbody>
<tr v-for="p in proposals" :key="p.id"><td>#{{p.id}} · {{p.scope}}</td><td>{{p.target}} · {{p.target_key||'—'}}</td><td>{{p.slot??'—'}}</td><td>{{proposalStatus[p.status]||p.status}}</td><td class="sub-meta" style="margin:0">{{p.rationale}}<template v-if="p.rollback_reason">（回滚：{{p.rollback_reason}}）</template></td></tr>
</tbody>
</table>
</div>
<small>候选提案会注入每周自适应候选池，只有通过双窗口 +2pp / 回撤门槛才生效；生效后落后影子 3pp 自动回滚。</small>
</details>
<template v-if="book">
<header>
<div><h3>{{book.name}}<em v-if="book.version"> v{{book.version }}</em></h3><small>{{book.label||'手动'}} · 可用现金 {{num(book.cash)}} 元 · 最近复盘 {{book.day||'—'}} · 计划交易日 {{book.next_day||'—'}}</small>
</div>
</header>
<p v-if="book.error" class="error-bar">{{book.error}}（下方为上次成功记录）</p>
<nav><button v-for="t in (slot?['持仓与计划','每日复盘','策略演化']:['持仓与计划','每日复盘','原账户明细'])" :key="t" class="btn" :class="{ghost:tab!==t}" @click="tab=t">{{t}}</button>
</nav>
<template v-if="tab==='持仓与计划'">
<form v-if="!slot" @submit.prevent="trade"><select v-model="side" aria-label="方向"><option value="buy">模拟买入</option><option value="sell">模拟卖出</option></select><input v-model="symbol" placeholder="六位证券代码" aria-label="证券代码" maxlength="6" required><input v-model.number="shares" type="number" min="1" aria-label="股数" required> 股 <button class="btn" :disabled="busy">确认委托</button>
</form>
<p>{{book.note||(slot?'首次收盘复盘后生成计划。':'手动账户不会自动下单。')}}</p>
<div class="screen-table-wrap">
<table class="screen-table">
<thead>
<tr><th>标的</th><th>持股</th><th>实际仓位</th><th>目标仓位</th><th>计划动作 / 原因</th>
</tr>
</thead>
<tbody>
<tr v-for="p in detailRows" :key="p.symbol"><td><button class="pick" @click="emit('select',p.symbol)">{{p.name}} · {{p.symbol}}</button></td><td>{{num(p.shares,2)}}</td><td>{{pct(p.current)}}</td><td>{{pct(p.target)}}</td><td>{{action(p.delta)}} {{p.reason}}</td>
</tr>
</tbody>
</table>
</div>
<p v-if="!detailRows.length">暂无持仓或委托。</p>
<p v-if="book.risk">收盘预算：{{book.risk.cap_pct==null?'数据不足，不据此清仓':pct(book.risk.cap_pct)}} · {{book.risk.allow_add?'可在预算内加仓':'禁止新增风险'}} <small>{{book.risk.reasons?.join('；')}}</small></p>
</template>
<template v-else-if="tab==='每日复盘'">
<p v-if="historyError" class="error-bar">{{historyError}}</p>
<p v-else-if="!history.length">暂无收盘复盘记录。</p>
<template v-else><label>回看交易日 <select v-model="date"><option v-for="h in history" :key="h.day">{{h.day}}</option></select></label>
<article v-if="report">
<h4>当日执行</h4>
<p v-if="!report.fills.length">没有需要执行的委托。</p>
<p v-for="f in report.fills" :key="`${f.symbol}-${report.fills.indexOf(f)}`">{{f.symbol}} · {{action(f.delta)}} · {{f.status}} · 成交价 {{num(f.price)}} · 费用 {{num(f.fee)}} <span v-if="f.actual_pct!=null">· 原计划目标 {{pct(f.target)}} / 收盘实际 {{pct(f.actual_pct)}}</span></p>
<p v-for="a in report.adjustments" :key="a.symbol">{{a.symbol}} · 因子变动 ×{{num(a.ratio,6)}}，折算为 {{num(a.units,4)}} 个总回报等价份额（非成交）</p>
<h4>写入共享记忆</h4>
<p>{{report.lesson}}</p>
<h4>{{report.next_day}} 操作计划</h4>
<p>{{report.note}} <small>{{report.skill}}</small>
</p>
<p v-for="o in report.orders" :key="o.symbol">{{o.name}} · {{pct(o.current)}} → {{pct(o.target)}} · {{action(o.delta)}}<template v-if="o.reason"> · {{o.reason}}</template></p>
<details v-if="report.memories?.length"><summary>本账历史教训（独立记忆）</summary>
<p v-for="m in report.memories" :key="m.title+m.as_of">{{m.as_of}} · {{(m.decision||'').slice(0,160)}}</p>
</details>
<p v-if="report.execution" class="sub-meta">执行问题已自动纳入自适应：{{report.execution.note}}（{{report.execution.cash_shortage_days}} 天）</p>
</article>
</template>
</template>
<template v-else-if="tab==='策略演化'">
<p v-if="!journal.length">还没有自动调整记录：新版本只在两个窗口都跑赢现任 +2pp 时才会生效。</p>
<article v-for="j in journal" :key="j.id">
<h4>{{j.day}} · {{decisionLabel[j.decision]||j.decision}}<small> · {{j.decided_by==='auto'?'自动':'人工'}}</small></h4>
<p>{{j.reason}}</p>
<small>触发：{{j.trigger}} · 版本 {{j.from_policy??'—'}} → {{j.to_policy??'—'}}</small>
</article>
</template>
<ManualPaperDetails v-else @select="emit('select',$event)" @context="emit('context',$event)"/>
</template>
</section>
</template>
<style scoped>.books header,.books nav,.books form{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:14px 0}.books header{justify-content:space-between}.books h3{margin:0 0 4px}.books small{color:var(--muted,#8595aa)}.books input{width:120px}.pick{background:none;border:none;color:inherit;cursor:pointer;text-align:left}.pick em,h3 em{font-style:normal;color:var(--muted,#8595aa);font-size:.85em}.selected{background:rgba(75,145,225,.14)}.books tbody tr{cursor:pointer}.books article{border-left:2px solid #5179a4;padding-left:16px}.compare{margin:14px 0}.compare summary{cursor:pointer;color:var(--muted,#8595aa);margin-bottom:8px}.compare small{display:block;margin-top:6px}.designed td{font-weight:600}.profiles p{margin:4px 0;font-size:.88em}.profiles small{display:block;margin-top:2px}.health{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:6px 0 10px;font-size:.9em;color:var(--muted,#8595aa)}.health .ok{color:#3f9d6b}.health .warn{color:#c9892f}.health .err{color:#c05050}</style>
