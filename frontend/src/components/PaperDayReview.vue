<script setup lang="ts">
import {computed,ref,watch} from 'vue'
import type {PaperReport} from '../paper'
import PaperIntentTrace from './PaperIntentTrace.vue'
const props=defineProps<{history:PaperReport[];historyError?:string;slot?:number}>()
const date=ref('')
watch(()=>props.history,h=>{if(!h.some(r=>r.day===date.value))date.value=h[0]?.day||''},{immediate:true})
const report=computed(()=>props.history.find(r=>r.day===date.value))
const num=(v:number|null|undefined,d=2)=>v==null?'—':v.toLocaleString('zh-CN',{maximumFractionDigits:d})
const pct=(v:number|null|undefined)=>v==null?'—':`${num(v)}%`
const action=(n:number|undefined)=>n==null?'—':n===0?'维持':`${n>0?'买入':'卖出'} ${num(Math.abs(n),0)} 股`
</script>
<template>
<p v-if="historyError" class="error-bar">{{historyError}}</p>
<p v-else-if="!history.length">暂无收盘复盘记录。</p>
<template v-else><label>回看交易日 <select v-model="date"><option v-for="h in history" :key="h.day">{{h.day}}</option></select></label>
<article v-if="report">
<PaperIntentTrace v-if="report.day && slot" :key="`${slot}-${report.day}`" :day="report.day" :slot="slot"/>
<h4>当日执行</h4>
<p v-if="!report.fills.length">没有需要执行的委托。</p>
<p v-for="f in report.fills" :key="`${f.symbol}-${report.fills.indexOf(f)}`">{{f.symbol}} · {{action(f.delta)}} · {{f.status}} · 成交价 {{num(f.price)}} · 费用 {{num(f.fee)}} <span v-if="f.actual_pct!=null">· 原计划目标 {{pct(f.target)}} / 收盘实际 {{pct(f.actual_pct)}}</span></p>
<p v-for="a in report.adjustments" :key="a.symbol">{{a.symbol}} · 因子变动 ×{{num(a.ratio,6)}}，折算为 {{num(a.units,4)}} 个总回报等价份额（非成交）</p>
<h4>写入共享记忆</h4>
<p>{{report.lesson}}</p>
<h4>{{report.next_day}} 操作计划</h4>
<p>{{report.note}} <small>{{report.skill}}</small>
</p>
<p v-for="o in report.orders" :key="o.symbol">{{o.name}}<template v-if="report.intent_actions?.[o.symbol]"> · 意向 {{report.intent_actions[o.symbol]}}</template> · {{pct(o.current)}} → {{pct(o.target)}} · {{action(o.delta)}}<template v-if="o.reason"> · {{o.reason}}</template></p>
<details v-if="report.memories?.length"><summary>本账历史教训（独立记忆）</summary>
<p v-for="m in report.memories" :key="m.title+m.as_of">{{m.as_of}} · {{(m.decision||'').slice(0,160)}}</p>
</details>
<p v-if="report.execution" class="sub-meta">执行问题已自动纳入自适应：{{report.execution.note}}（{{report.execution.cash_shortage_days}} 天）</p>
</article>
</template>
</template>
