<script setup lang="ts">
import {computed, onMounted, ref, watch} from 'vue'
import {api} from '../api'
import type {PaperBook, PaperReport} from '../paper'
import type {StockContextPayload} from '../types'
import ManualPaperDetails from './ManualPaperDetails.vue'
const emit=defineEmits<{(e:'select',symbol:string):void;(e:'context',p:StockContextPayload):void}>()
const books=ref<PaperBook[]>([]), slot=ref(0), tab=ref('持仓与计划'), busy=ref(false), error=ref(''), message=ref('')
const history=ref<PaperReport[]>([]), date=ref(''), historyError=ref(''), symbol=ref(''), shares=ref(100), side=ref('buy')
const book=computed(()=>books.value.find(b=>b.slot===slot.value)), report=computed(()=>history.value.find(h=>h.day===date.value))
const detailRows=computed(()=>{
 const b=book.value;if(!b)return []
 const ids=new Set([...b.positions.map(p=>p.symbol),...b.orders.map(o=>o.symbol)])
 return [...ids].map(symbol=>{const p=b.positions.find(x=>x.symbol===symbol),o=b.orders.find(x=>x.symbol===symbol); return {symbol,name:(p||o)?.name,shares:p?.shares||0,current:b.total?100*(p?.market_value||0)/b.total:0,target:o?.target,delta:o?.delta}})
})
const num=(v:number|null|undefined,d=2)=>v==null?'—':v.toLocaleString('zh-CN',{maximumFractionDigits:d})
const pct=(v:number|null|undefined)=>v==null?'—':`${num(v)}%`
const action=(n:number|undefined)=>n==null?'—':n===0?'维持':`${n>0?'买入':'卖出'} ${num(Math.abs(n),0)} 股`
let ticket=0
async function loadHistory(){const id=++ticket; history.value=[];date.value='';historyError.value='';try{const h=await api.paperHistory(slot.value);if(id===ticket){history.value=h;date.value=h[0]?.day||''}}catch(e){if(id===ticket) historyError.value=String(e)}}
async function refresh(){books.value=(await api.paperBooks()).books;await loadHistory()}
async function perform(fn:()=>Promise<void>){if(busy.value)return;busy.value=true;error.value='';message.value='';try{await fn()}catch(e){error.value=String(e)}finally{busy.value=false}}
async function closeDay(){await perform(async()=>{const r=await api.paperClose();if(r.errors.length)error.value=r.errors.join('；');else message.value=`${r.day} 复盘已完成`;await refresh()})}
async function trade(){const code=symbol.value.trim();if(!/^\d{6}$/.test(code)||!Number.isInteger(shares.value)||shares.value<=0){error.value='请输入六位证券代码和正整数股数';return}if(!window.confirm(`确认模拟${side.value==='buy'?'买入':'卖出'} ${code} ${shares.value} 股？按本地面板最新收盘价成交。`))return;await perform(async()=>{const r=await api.paperTrade(code,side.value,shares.value);message.value=`${r.trade_date} 已成交，价格 ${r.price}，费用 ${r.fee} 元`;await refresh()})}
watch(slot,()=>{tab.value='持仓与计划';void loadHistory()});onMounted(()=>perform(refresh))
</script>
<template>
<section class="panel card books">
<header>
<div><h3>模拟持仓</h3><small>一个手动账户 · 五个独立策略组合</small>
</div>
<div><button class="btn ghost" :disabled="busy" @click="perform(refresh)">刷新</button> <button class="btn" :disabled="busy" @click="closeDay">{{busy?'处理中…':'运行收盘复盘'}}</button>
</div>
</header>
<p v-if="error" class="error-bar" role="alert">{{error}}</p>
<p v-if="message" role="status">{{message}}</p>
<div class="screen-table-wrap">
<table class="screen-table">
<thead>
<tr><th>组合 / 策略</th><th>仓位</th><th>总资产</th><th>当日收益</th><th>累计收益</th><th>超额 · 沪深300</th><th>次日计划</th>
</tr>
</thead>
<tbody>
<tr v-for="b in books" :key="b.slot" :class="{selected:b.slot===slot}" @click="slot=b.slot"><td><button class="pick" @click="slot=b.slot">{{b.slot?`0${b.slot} · `:''}}{{b.name}}</button></td><td>{{pct(b.total?100*(1-b.cash/b.total):0)}}</td><td>{{num(b.total,0)}}</td><td>{{pct(b.daily)}}</td><td>{{pct(b.pnl)}}</td><td>{{pct(b.excess)}}</td><td>{{b.error?'复盘失败':b.note||(b.slot?'尚未复盘':'手动操作')}}</td>
</tr>
</tbody>
</table>
</div>
<template v-if="book">
<header>
<div><h3>{{book.name}}</h3><small>可用现金 {{num(book.cash)}} 元 · 最近复盘 {{book.day||'—'}} · 计划交易日 {{book.next_day||'—'}}</small>
</div>
</header>
<p v-if="book.error" class="error-bar">{{book.error}}（下方为上次成功记录）</p>
<nav><button v-for="t in (slot?['持仓与计划','每日复盘']:['持仓与计划','每日复盘','原账户明细'])" :key="t" class="btn" :class="{ghost:tab!==t}" @click="tab=t">{{t}}</button>
</nav>
<template v-if="tab==='持仓与计划'">
<form v-if="!slot" @submit.prevent="trade"><select v-model="side" aria-label="方向"><option value="buy">模拟买入</option><option value="sell">模拟卖出</option></select><input v-model="symbol" placeholder="六位证券代码" aria-label="证券代码" maxlength="6" required><input v-model.number="shares" type="number" min="1" aria-label="股数" required> 股 <button class="btn" :disabled="busy">确认委托</button>
</form>
<p>{{book.note||(slot?'首次收盘复盘后生成计划。':'手动账户不会自动下单。')}}</p>
<div class="screen-table-wrap">
<table class="screen-table">
<thead>
<tr><th>标的</th><th>持股</th><th>当前仓位</th><th>目标仓位</th><th>计划动作</th>
</tr>
</thead>
<tbody>
<tr v-for="p in detailRows" :key="p.symbol"><td><button class="pick" @click="emit('select',p.symbol)">{{p.name}} · {{p.symbol}}</button></td><td>{{num(p.shares,0)}}</td><td>{{pct(p.current)}}</td><td>{{pct(p.target)}}</td><td>{{action(p.delta)}}</td>
</tr>
</tbody>
</table>
</div>
<p v-if="!detailRows.length">暂无持仓或委托。</p>
</template>
<template v-else-if="tab==='每日复盘'">
<p v-if="historyError" class="error-bar">{{historyError}}</p>
<p v-else-if="!history.length">暂无收盘复盘记录。</p>
<template v-else><label>回看交易日 <select v-model="date"><option v-for="h in history" :key="h.day">{{h.day}}</option></select></label>
<article v-if="report">
<h4>当日执行</h4>
<p v-if="!report.fills.length">没有需要执行的委托。</p>
<p v-for="f in report.fills" :key="`${f.symbol}-${report.fills.indexOf(f)}`">{{f.symbol}} · {{action(f.delta)}} · {{f.status}} · 成交价 {{num(f.price)}} · 费用 {{num(f.fee)}}</p>
<h4>写入共享记忆</h4>
<p>{{report.lesson}}</p>
<h4>{{report.next_day}} 操作计划</h4>
<p>{{report.note}} <small>{{report.skill}}</small>
</p>
<p v-for="o in report.orders" :key="o.symbol">{{o.name}} · {{pct(o.current)}} → {{pct(o.target)}} · {{action(o.delta)}}</p>
<details v-if="report.memories?.length"><summary>可参考的历史记忆</summary>
<p v-for="m in report.memories" :key="m.title+m.as_of">{{m.as_of}} · {{m.decision}}</p>
</details>
<aside v-if="report.proposal">
<h4>Skill 升级提议 · {{report.proposal.status}}</h4>
<p>{{report.proposal.rule}}</p><small>证据日期：{{report.proposal.evidence.join('、')}} · 当前规则未变更</small>
</aside>
</article>
</template>
</template>
<ManualPaperDetails v-else @select="emit('select',$event)" @context="emit('context',$event)"/>
</template>
</section>
</template>
<style scoped>.books header,.books nav,.books form{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:14px 0}.books header{justify-content:space-between}.books h3{margin:0 0 4px}.books small{color:var(--muted,#8595aa)}.books input{width:120px}.pick{background:none;border:none;color:inherit;cursor:pointer;text-align:left}.selected{background:rgba(75,145,225,.14)}.books tbody tr{cursor:pointer}.books article{border-left:2px solid #5179a4;padding-left:16px}</style>
