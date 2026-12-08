<script setup lang="ts">
import {computed, onMounted, ref, watch} from 'vue'
import {tradingAgentName} from '../paper'
import {api} from '../api'
import {workspaceLinks} from '../navigation'
import type {PaperTab} from '../navigation'
import type {EvolutionProposal, PaperBook, PaperHealth, PaperJournalEntry, PaperReport, PaperSkillEvolution} from '../paper'
import type {StockContextPayload} from '../types'
import PaperDayReview from './PaperDayReview.vue'
import PaperReturns from './PaperReturns.vue'
import ManualPaperDetails from './ManualPaperDetails.vue'
const props=defineProps<{tab:PaperTab}>()
const emit=defineEmits<{(e:'select',symbol:string):void;(e:'context',p:StockContextPayload):void}>()
const books=ref<PaperBook[]>([]), journal=ref<PaperJournalEntry[]>([]), health=ref<PaperHealth|null>(null), proposals=ref<EvolutionProposal[]>([])
const skillEvolution=ref<PaperSkillEvolution|null>(null), skillError=ref('')
const journalLoading=ref(false), journalError=ref('')
const skillStatus:Record<string,string>={testing:'前瞻对照中',ready:'待复核并自动发布',active:'已生效',rejected:'未通过',stale:'基线已变更',rolled_back:'已回滚'}
const slot=ref(0), busy=ref(false), error=ref(''), message=ref('')
const archives=ref<Record<number,PaperReport[]>>({}), archiveErrors=ref<Record<number,string>>({})
const autoBooks=computed(()=>books.value.filter(b=>b.slot>0))
const activeSlot=computed(()=>autoBooks.value.some(b=>b.slot===slot.value) ? slot.value
  : props.tab==='positions' ? 0 : autoBooks.value[0]?.slot ?? 0)
const history=computed(()=>archives.value[activeSlot.value]||[]), historyError=computed(()=>archiveErrors.value[activeSlot.value])
const pageTitle=computed(()=>workspaceLinks.paper.find(link=>link.tab===props.tab)?.label)
const positionsVisited=ref(props.tab==='positions')
const manual=ref<InstanceType<typeof ManualPaperDetails>|null>(null)
const symbol=ref(''), shares=ref(100), side=ref('buy')
const book=computed(()=>autoBooks.value.find(b=>b.slot===activeSlot.value))
const detailRows=computed(()=>{
 const b=book.value;if(!b)return []
 const ids=new Set([...b.positions.map(p=>p.symbol),...b.orders.map(o=>o.symbol)])
 return [...ids].map(symbol=>{const p=b.positions.find(x=>x.symbol===symbol),o=b.orders.find(x=>x.symbol===symbol); return {symbol,name:(p||o)?.name,shares:p?.shares||0,current:b.total?100*(p?.market_value||0)/b.total:0,target:o?.target,delta:o?.delta,reason:o?.reason}})
})
const num=(v:number|null|undefined,d=2)=>v==null?'—':v.toLocaleString('zh-CN',{maximumFractionDigits:d})
const pct=(v:number|null|undefined)=>v==null?'—':`${num(v)}%`
const signed=(v:number|null|undefined)=>v==null?'—':`${v>0?'+':''}${num(v)}%`
const action=(n:number|undefined)=>n==null?'—':n===0?'维持':`${n>0?'买入':'卖出'} ${num(Math.abs(n),0)} 股`
const decisionLabel:Record<string,string>={keep:'保持',tune:'调参',rotate:'轮换',derisk:'降仓',revert:'回滚',reject:'否决',blocked:'冷却'}
const proposalStatus:Record<string,string>={candidate:'候选（待验证）',validated:'已验证',promoted:'已生效',rejected:'已否决',rolled_back:'已回滚'}
let journalRequest=0
async function loadJournal(){
 const request=++journalRequest,id=activeSlot.value
 journal.value=[]
 journalError.value=''
 journalLoading.value=!!id&&props.tab==='evolution'
 if(!id||props.tab!=='evolution')return
 try{const rows=(await api.paperJournal(id)).journal;if(journalRequest===request)journal.value=rows}
 catch(e){if(journalRequest===request)journalError.value=String(e)}
 finally{if(journalRequest===request)journalLoading.value=false}
}
async function refresh(){
 books.value=(await api.paperBooks()).books
 await Promise.all([
   ...autoBooks.value.map(async b=>{try{archives.value[b.slot]=await api.paperHistory(b.slot);delete archiveErrors.value[b.slot]}catch(e){archiveErrors.value[b.slot]=String(e)}}),
   api.paperHealth().then(r=>health.value=r),api.evolutionProposals().then(r=>proposals.value=r.proposals),
   api.paperSkillEvolution().then(r=>{skillEvolution.value=r;skillError.value=''}).catch(e=>{skillEvolution.value=null;skillError.value=String(e)})
 ])
}
async function refreshAccount(){await Promise.all([refresh(),props.tab==='positions'?manual.value?.load():loadJournal()])}
async function perform(fn:()=>Promise<void>){if(busy.value)return;busy.value=true;error.value='';message.value='';try{await fn()}catch(e){error.value=String(e)}finally{busy.value=false}}
async function rollbackSkill(id:number){
 const reason=window.prompt('确认回滚自动仓决策 Skill？请输入原因。')
 if(!reason?.trim())return
 await perform(async()=>{skillEvolution.value=await api.paperSkillRollback(id,reason.trim());message.value='已回滚，后续收盘决策使用基线版本。'})
}
async function catchUp(){await perform(async()=>{const r=await api.paperCatchup();message.value=r.ok?(r.skipped?`无需补跑：${r.reason||''}`:'补跑完成'):`补跑未完成：${r.reason||''}`;await Promise.all([refresh(),manual.value?.load()])})}
async function closeDay(){await perform(async()=>{const r=await api.paperClose();if(r.errors.length)error.value=r.errors.join('；');else message.value=r.warnings?.length?r.warnings.join('；'):`${r.day} 复盘已完成`;await Promise.all([refresh(),manual.value?.load()])})}
async function trade(){const code=symbol.value.trim();if(!/^\d{6}$/.test(code)||!Number.isInteger(shares.value)||shares.value<=0){error.value='请输入六位证券代码和正整数股数';return}if(!window.confirm(`确认模拟${side.value==='buy'?'买入':'卖出'} ${code} ${shares.value} 股？按本地面板最新收盘价成交。`))return;await perform(async()=>{const r=await api.paperTrade(code,side.value,shares.value);message.value=`${r.trade_date} 已成交，价格 ${r.price}，费用 ${r.fee} 元`;await Promise.all([refresh(),manual.value?.load()])})}
watch([activeSlot,()=>props.tab],()=>{if(props.tab==='positions')positionsVisited.value=true;void loadJournal()})
onMounted(()=>perform(refresh))
</script>
<template>
<section class="workbench-page books">
<header class="workbench-head">
  <div>
    <p class="workbench-kicker">模拟组合</p>
    <h2>{{pageTitle}}</h2>
    <p class="workbench-meta">行情数据日 {{health?.day||'—'}}</p>
  </div>
  <div class="workbench-actions">
    <button type="button" class="btn ghost" :disabled="busy" @click="perform(refreshAccount)">{{busy?'处理中…':'刷新'}}</button>
    <button v-if="tab==='review'" type="button" class="btn" :disabled="busy" @click="closeDay">运行收盘复盘</button>
  </div>
</header>
<p v-if="error" class="error-bar" role="alert">{{error}}</p><p v-if="message" role="status">{{message}}</p>

<section v-if="positionsVisited" v-show="tab==='positions'" class="workbench-surface">
<h3>我的手动组合</h3>
<p class="sub-meta">买入受默认市场仓位上限约束，卖出不受限制。</p>
<form @submit.prevent="trade"><select v-model="side" aria-label="方向"><option value="buy">模拟买入</option><option value="sell">模拟卖出</option></select><input v-model="symbol" placeholder="六位证券代码" aria-label="证券代码" maxlength="6" required><input v-model.number="shares" type="number" min="1" aria-label="股数" required> 股 <button class="btn" :disabled="busy">确认委托</button>
</form>
<ManualPaperDetails ref="manual" @select="emit('select',$event)" @context="emit('context',$event)"/>
</section>

<section v-if="tab==='review'" class="workbench-surface">
<h3>收盘复盘状态</h3>
<div v-if="health" class="health" role="status">
  <span :class="{ok: health.closed && !health.missing.length, warn: health.closed && health.missing.length}">
    数据日 {{health.day||'—'}} · 复盘至 {{health.last_review||'—'}}
    <template v-if="!health.closed">（未收盘，收盘后再补）</template>
    <template v-else-if="health.waiting_first_close"> · 旧账已归档，等待下一条收盘记录</template>
    <template v-else-if="health.missing.length"> · 待复盘：{{health.missing.map(tradingAgentName).join('、')}}</template>
    <template v-else> · 当日已记账</template>
  </span>
  <span v-if="health.state.last_error" class="err">上次失败：{{health.state.last_error}}</span>
  <button class="btn ghost" :disabled="busy || !health.can_catchup" @click="catchUp">补跑</button>
</div>
<p v-else class="sub-meta">{{busy?'正在读取复盘状态…':'暂无复盘状态。'}}</p>
</section>

<section v-if="positionsVisited" v-show="tab==='positions'" class="workbench-surface">
<h3>自动模拟组合</h3>
<p class="sub-meta">独立记账 · 账户固定，策略可变</p>
<PaperReturns :books="autoBooks" :archives="archives" :errors="archiveErrors"/>
<div class="screen-table-wrap">
<table class="screen-table account-table">
<thead>
<tr><th>交易账户</th><th>当前策略</th><th>周期</th><th>仓位</th><th>总资产</th><th>当日收益</th><th>累计收益</th><th>超额 · 沪深300</th><th>次日计划</th>
</tr>
</thead>
<tbody>
<tr v-for="b in autoBooks" :key="b.slot" :class="{selected:b.slot===slot}" @click="slot=slot===b.slot?0:b.slot"><td><button class="pick" :aria-expanded="slot===b.slot" @click.stop="slot=slot===b.slot?0:b.slot">{{tradingAgentName(b.slot)}}</button></td><td>{{b.name}}<em v-if="b.version"> v{{b.version }}</em></td><td>{{b.label||'—'}}</td><td>{{pct(b.total?100*(1-b.cash/b.total):0)}}</td><td>{{num(b.total,0)}}</td><td>{{signed(b.daily)}}</td><td>{{signed(b.pnl)}}</td><td>{{signed(b.excess)}}</td><td>{{b.error?'复盘失败':b.note||(b.slot?'尚未复盘':'手动操作')}}</td>
</tr>
</tbody>
</table>
</div>
</section>

<section v-if="tab==='evolution'" class="workbench-surface">
<h3>策略版本与提案</h3>
<details class="compare">
<summary>决策 Skill · {{skillEvolution?.active || '进化与版本记录'}}</summary>
<p v-if="skillError" class="sub-meta">无法读取 Skill 状态：{{skillError}}</p>
<template v-else-if="skillEvolution">
<p class="sub-meta">三个自动仓共用已验证经验。候选版本只跑对照，不参与正式下单；达标后自动发布，下次收盘决策生效，可人工回滚。</p>
<p v-if="!skillEvolution.proposals.length" class="sub-meta">尚无达到重复验证门槛的经验，继续使用当前版本。</p>
<article v-for="p in skillEvolution.proposals" :key="p.id">
  <h4>{{p.version}} · {{skillStatus[p.status]||p.status}}</h4>
  <p>基线 {{p.parent}} · {{p.day}} 提案 · 经验样本 {{p.evidence.length}} 条</p>
  <p>有效对照 {{p.gate.pairs}} 组 · 有效差异 {{p.gate.changed}} 组 · 平均差 {{num(p.gate.mean_edge_bps)}} 基点</p>
  <button v-if="p.status==='active'" class="btn ghost" :disabled="busy" @click="rollbackSkill(p.id)">回滚 Skill</button>
</article>
<small v-for="r in skillEvolution.releases" :key="r.id">{{r.at}} · {{r.action==='publish'?'发布':'回滚'}}提案 #{{r.proposal_id}}</small>
</template>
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
</section>

<section v-if="book || tab!=='positions'" class="workbench-surface">
<div v-if="tab!=='positions'" class="account-picker">
  <label for="paper-account">自动组合</label>
  <select id="paper-account" :value="activeSlot" :disabled="!autoBooks.length" @change="slot=Number(($event.target as HTMLSelectElement).value)">
    <option v-if="!autoBooks.length" value="0">{{busy?'正在读取…':'暂无自动组合'}}</option>
    <option v-for="item in autoBooks" :key="item.slot" :value="item.slot">{{tradingAgentName(item.slot)}}</option>
  </select>
</div>
<template v-if="book">
<header>
<div><h3>{{tradingAgentName(book.slot)}}</h3><small>当前策略：{{book.name}}<em v-if="book.version"> v{{book.version }}</em> · </small><small>{{book.label||'手动'}} · 可用现金 {{num(book.cash)}} 元 · 最近复盘 {{book.day||'—'}} · 计划交易日 {{book.next_day||'—'}}</small>
</div>
</header>
<p v-if="book.error" class="error-bar">{{book.error}}（下方为上次成功记录）</p>
<template v-if="tab==='positions'">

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
<p v-if="book.risk">收盘预算<template v-if="book.risk.version==='market_v5_2d'">（v5 · 升仓两日确认）</template>：{{book.risk.cap_pct==null?'数据不足，不据此清仓':pct(book.risk.cap_pct)}} · {{book.risk.cap_pct!=null && book.risk.applied===false?'非调仓日，不据此改仓':book.risk.allow_add?'可在预算内加仓':'禁止新增风险'}} <small>{{book.risk.reasons?.join('；')}}</small></p>
</template>
<template v-else-if="tab==='review'">
<PaperDayReview :history="history" :history-error="historyError" :slot="activeSlot"/>
</template>
<template v-else>
<p v-if="journalLoading" class="loading">正在读取自动调整记录…</p>
<p v-else-if="journalError" class="error-bar" role="status">自动调整记录读取失败：{{journalError}}</p>
<p v-else-if="!journal.length">还没有自动调整记录：新版本只在两个窗口都跑赢现任 +2pp 时才会生效。</p>
<article v-for="j in journal" :key="j.id">
<h4>{{j.day}} · {{decisionLabel[j.decision]||j.decision}}<small> · {{j.decided_by==='auto'?'自动':'人工'}}</small></h4>
<p>{{j.reason}}</p>
<small>触发：{{j.trigger}} · 版本 {{j.from_policy??'—'}} → {{j.to_policy??'—'}}</small>
</article>
</template>

</template>
</section>
</section>
</template>
<style scoped>
.books h3 { margin: 0 0 4px; }
.books small { color: var(--muted); }
.books form, .account-picker, .health {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.books form { margin: 12px 0; padding: 12px; background: var(--bg-soft); border-radius: 8px; }
.books form input { width: 120px; }
.books form :is(input, select), .account-picker select {
  min-height: 36px;
  max-width: 100%;
  padding: 5px 8px;
  border: 1px solid var(--border);
  border-radius: 7px;
  color: var(--text);
  background: var(--panel);
}
.account-picker { margin-bottom: 16px; }
.pick { background: none; border: 0; color: inherit; cursor: pointer; text-align: left; }
.books em { font-style: normal; color: var(--muted); font-size: .85em; }
.account-table tbody tr { cursor: pointer; }
.account-table tr.selected { background: var(--accent-soft); }
.books .screen-table { font-variant-numeric: tabular-nums; }
.books article { border-left: 2px solid var(--border); padding-left: 16px; }
.compare { margin: 12px 0; }
.compare summary { cursor: pointer; color: var(--muted); margin-bottom: 8px; }
.compare small { display: block; margin-top: 6px; }
.health { margin: 8px 0; color: var(--muted); }
.health .ok { color: var(--text); }
.health .warn { color: var(--warn-text); }
.health .err { color: var(--up-text); }
</style>
