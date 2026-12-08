<script setup lang="ts">
import { chartInk, onChartThemeChange } from '../chartTheme'
import {computed, nextTick, onActivated, onBeforeUnmount, onMounted, ref, watch} from 'vue'
import * as echarts from '../charts'
import {tradingAgentName} from '../paper'
import type {PaperBook,PaperReport} from '../paper'
const props=defineProps<{books:PaperBook[];archives:Record<number,PaperReport[]>;errors:Record<number,string>}>()
const host=ref<HTMLDivElement|null>(null)
const series=computed(()=>props.books.map(b=>({name:tradingAgentName(b.slot),values:new Map((props.archives[b.slot]||[]).filter(r=>r.day && Number.isFinite(r.pnl)).map(r=>[r.day!,r.pnl]))})))
const dates=computed(()=>Array.from(new Set(series.value.flatMap(s=>Array.from(s.values.keys())))).sort())
const failed=computed(()=>props.books.filter(b=>props.errors[b.slot]).map(b=>tradingAgentName(b.slot)).join('、'))
let chart:echarts.ECharts|undefined, observer:ResizeObserver|undefined
function draw(){
 if(!host.value || !host.value.clientWidth)return
 chart??=echarts.init(host.value)
 chart.setOption({animation:false,color:[chartInk('--accent', '#619afa'),'#56beae','#e6ae55','#b291ed','#ec878b'],
  tooltip:{trigger:'axis',valueFormatter:(v:unknown)=>typeof v==='number'?`${v.toFixed(2)}%`:'—'},
  legend:{type:'scroll',bottom:0,textStyle:{color:chartInk('--muted', '#92a0b3')}},grid:{top:18,right:18,left:12,bottom:54,containLabel:true},
  xAxis:{type:'category',data:dates.value,boundaryGap:dates.value.length===1,axisLabel:{color:chartInk('--muted', '#92a0b3'),hideOverlap:true}},
  yAxis:{type:'value',axisLabel:{formatter:'{value}%',color:chartInk('--muted', '#92a0b3')},splitLine:{lineStyle:{color:chartInk('--border-soft', 'rgba(140,155,178,.16)')}}},
  series:series.value.map(s=>({name:s.name,type:'line',showSymbol:dates.value.length<12,connectNulls:false,data:dates.value.map(d=>s.values.get(d)??null)}))
 },{replaceMerge:['series']});chart.resize()
}
onMounted(()=>{if(host.value){observer=new ResizeObserver(draw);observer.observe(host.value)}draw()})
watch(series,()=>nextTick(draw));onActivated(()=>nextTick(draw));onBeforeUnmount(()=>{observer?.disconnect();chart?.dispose()})

onChartThemeChange(() => {
  if (chart) draw()
})
</script>
<template><section class="returns"><h4>累计收益率对比</h4><small>按组合初始资金计算 · 收盘记录 · 按交易账户追踪，切换策略不重置曲线</small>
<p v-if="failed" role="status">部分收益记录未能刷新：{{failed}}</p>
<div v-show="dates.length" ref="host" class="plot" role="img" :aria-label="`自动组合的累计收益率，覆盖 ${dates.length} 个记录日`"></div>
<p v-if="!dates.length">暂无可绘制的收盘收益记录。</p><small v-else-if="dates.length===1">目前只有一个记录日，仅显示实际收益点。</small>
</section></template>
<style scoped>.returns{margin:16px 0;padding:16px;border:1px solid rgba(137,155,180,.23);border-radius:8px}.returns h4{margin:0 0 4px}.returns small,.returns p{color:var(--muted,#8595aa)}.plot{height:250px;width:100%}</style>
