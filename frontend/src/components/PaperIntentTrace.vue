<script setup lang="ts">
import {onMounted,ref} from 'vue'
import {api} from '../api'
import type {IntentTrace} from '../paper'
const props=defineProps<{day:string;slot?:number}>()
const data=ref<IntentTrace|null>(null),error=ref('')
async function load(){try{error.value='';data.value=await api.paperIntent(props.day,props.slot||1)}catch(e){error.value=String(e)}}
onMounted(load)
</script>
<template>
<section class="trace"><h4>逐股意向 → 目标仓位</h4><small>③ 模型只判断买入/持有/减持/退出并给理由与失效条件；④ 由固定规则分配权重。下方「当日执行」是次日收盘成交。</small>
<p v-if="error">{{error}} <button @click="load">重试</button></p>
<p v-else-if="!data">读取中…</p>
<p v-else-if="data.status==='absent'">该日没有冻结的影子决策，不事后补造。</p>
<p v-else-if="data.status==='pending'">意向评估尚未完成。<button @click="load">刷新</button></p>
<template v-else>
<p>{{data.policy_name}} v{{data.policy_version}} · 市场预算 {{data.risk?.cap_pct==null?'未知':data.risk.cap_pct+'%'}} · 组合上限 {{data.limit_pct}}% · {{data.risk?.allow_add?'允许预算内加仓':'禁止新增风险'}}</p>
<small v-if="data.risk?.reasons?.length">{{data.risk.reasons.join('；')}}</small>
<p>逐股评估 {{data.evaluated}} / {{data.rows?.length??0}} · 计划执行日 {{data.next_day}} · {{data.replay_ok?'目标重放一致':'目标重放不一致'}}</p>
<p v-if="!data.rows?.length">无候选、无旧仓，本日无委托。</p>
<details v-for="r in data.rows" :key="r.symbol"><summary>{{r.symbol}} {{r.name}} · {{r.rank?'候选 #'+r.rank:'已有持仓'}} → {{r.intent.action}} → 目标 {{r.target}}% · {{r.execution}}</summary>
<p>判断：{{r.intent.reason}}　<span v-if="r.intent.action!=='未评估'">优先级：{{r.intent.priority}}　</span>失效条件：{{r.intent.invalid||'—'}}</p>
<p>影子仓位：{{r.current}}% → {{r.target}}% · 调整 {{r.delta}} 股 · {{r.reason}}<span v-if="r.fill"> · 成交价 {{r.fill.price??'—'}} · 执行日实际 {{r.fill.actual_pct}}%</span></p>
<small>证据日 {{day}} · 引用字段 {{r.intent.evidence.join('、')||'无'}}</small>
<pre v-if="r.intent.evidence.length">{{Object.fromEntries(r.intent.evidence.map(k=>[k,r.evidence[k]]))}}</pre>
</details></template></section>
</template>
<style scoped>.trace{padding:12px;border:1px solid #46586a;border-radius:8px}.trace h4{margin:0 0 6px}.trace details{margin:8px 0}.trace summary{cursor:pointer}.trace pre{max-height:12rem;overflow:auto}</style>
