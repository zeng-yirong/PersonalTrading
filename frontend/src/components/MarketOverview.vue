<script setup lang="ts">
import { computed, ref } from 'vue'
import type {
  MarketBreadth,
  MarketBreadthMap,
  MarketLimit,
  MarketMoney,
  MarketOverview,
  MarketSectors,
  StockContextPayload,
  StockRef,
} from '../types'

const props = defineProps<{
  data: MarketOverview | null
  loading: boolean
  error: string
}>()

const emit = defineEmits<{
  (e: 'refresh'): void
  (e: 'select', payload: StockRef): void
  (e: 'context', payload: StockContextPayload): void
  (e: 'openDaily'): void
}>()

const breadthKind = ref<'stock' | 'etf' | 'hk'>('stock')
const breadthMap = computed<MarketBreadthMap>(() => props.data?.breadth ?? {})
const breadth = computed<MarketBreadth | null>(() => {
  const row = breadthMap.value[breadthKind.value]
  return row ?? null
})
const breadthTabs = computed(() => [
  { key: 'stock' as const, label: 'A股', row: breadthMap.value.stock ?? null },
  { key: 'etf' as const, label: 'ETF', row: breadthMap.value.etf ?? null },
  { key: 'hk' as const, label: '港股', row: breadthMap.value.hk ?? null },
])
const limit = computed<MarketLimit | null>(() => props.data?.limit ?? null)
const money = computed<MarketMoney | null>(() => props.data?.money ?? null)
const sectors = computed<MarketSectors | null>(() => props.data?.sectors ?? null)
const indices = computed(() => props.data?.indices ?? [])
const sectorLevel = ref<'1' | '2'>('1')
const sectorBucket = computed(() => {
  const row = sectors.value
  if (!row) return null
  return (sectorLevel.value === '2' ? row.level2 : row.level1) ?? null
})
const distribution = computed(() => props.data?.distribution ?? [])
const stream = computed(() => props.data?.money_by_industry ?? null)
const north = computed(() => props.data?.north ?? null)
function distWidth(value: number): string {
  const rows = distribution.value
  const max = Math.max(1, ...rows.map((row) => row.count))
  return `${Math.max(2, (value / max) * 100)}%`
}

const sectorTop = computed(() => (sectorBucket.value?.top ?? sectors.value?.top ?? []).slice(0, 5))
const sectorBottom = computed(() => (sectorBucket.value?.bottom ?? sectors.value?.bottom ?? []).slice(0, 5))

const breadthTotal = computed(() => {
  const row = breadth.value
  if (!row) return 0
  return row.up + row.down + row.flat
})

/** 某块数据的日期早于面板数据日，就明确标「滞后」，而不是假装是今天。 */
function stale(day: string | null | undefined): boolean {
  const asOf = props.data?.as_of
  return Boolean(day && asOf && day < asOf)
}

function ladderWidth(value: number | undefined, total: number | undefined): string {
  const part = Number(value ?? 0)
  const whole = Number(total ?? 0)
  if (!whole) return '0%'
  return `${Math.max(4, Math.min(100, (part / whole) * 100))}%`
}

function num(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—'
  return value.toLocaleString('zh-CN', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  })
}

function pct(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—'
  return `${value > 0 ? '+' : ''}${value.toFixed(2)}%`
}

function tone(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value) || value === 0) return 'flat'
  return value > 0 ? 'up' : 'down'
}

/** 后端三种金额口径：指数 amount 为千元，板块/资金为万元，宽度成交额为元。 */
function yi(value: number | null | undefined, unit: 'yuan' | 'wan' | 'qian', digits = 1): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—'
  const scaled = unit === 'yuan' ? value / 1e8 : unit === 'wan' ? value / 1e4 : value / 1e5
  if (Math.abs(scaled) >= 10000) return `${(scaled / 10000).toFixed(2)} 万亿`
  return `${scaled.toFixed(digits)} 亿`
}

function breadthWidth(value: number): string {
  if (!breadthTotal.value) return '0%'
  return `${(value / breadthTotal.value) * 100}%`
}

</script>

<template>
  <section class="panel market-head">
    <div>
      <div class="market-title">
        <h2>今日大盘</h2>
        <span class="badge">数据日 {{ data?.as_of || '—' }}</span>
        <span v-if="data?.prev_date" class="badge">上一交易日 {{ data?.prev_date }}</span>
        <span v-if="loading" class="loading">读取中…</span>
      </div>
      <div class="market-sub">
        指数 · 涨跌家数 · 涨跌停 · 两市成交额 · 主力资金 · 板块轮动 · 热门股
      </div>
    </div>
    <div class="market-actions">
      <button
        class="btn primary"
        @click="emit('openDaily')"
      >
        打开今日复盘
      </button>
      <button class="btn ghost" :disabled="loading" @click="emit('refresh')">
        {{ loading ? '刷新中…' : '刷新' }}
      </button>
    </div>
  </section>

  <div v-if="error" class="error-bar">{{ error }}</div>

  <template v-if="data">
    <div class="index-grid">
      <div v-for="index in indices" :key="index.code" class="panel index-card">
        <div class="index-label">
          <span>{{ index.label }}</span>
          <span class="mono">{{ index.code }}</span>
        </div>
        <div class="index-close" :class="tone(index.pct_chg)">{{ num(index.close) }}</div>
        <div class="index-foot">
          <span :class="tone(index.pct_chg)">{{ pct(index.pct_chg) }}</span>
          <span>成交 {{ yi(index.amount, 'qian') }}</span>
        </div>
      </div>
      <div v-if="!indices.length" class="panel index-card">
        <div class="loading">暂无指数数据</div>
      </div>
    </div>

    <div class="market-grid">
      <div class="panel market-card span-2">
        <div class="market-card-head">
          <h3>涨跌家数</h3>
          <div class="market-tabs">
            <button
              v-for="tab in breadthTabs"
              :key="tab.key"
              type="button"
              class="market-tab"
              :class="{ active: breadthKind === tab.key }"
              :disabled="!tab.row"
              :title="tab.row ? `${tab.label} ${tab.row.up + tab.row.down + tab.row.flat} 只` : '本地面板未覆盖'"
              @click="breadthKind = tab.key"
            >
              {{ tab.label }}
            </button>
          </div>
          <span class="market-card-note">
            数据日 {{ data.as_of || '—' }}
          </span>
        </div>
        <template v-if="breadth">
          <div class="market-big">
            {{ breadthTotal.toLocaleString('zh-CN') }}
            <small>{{ breadthKind === 'stock' ? '只 A 股' : breadthKind === 'etf' ? '只 ETF' : '只港股' }}</small>
          </div>
          <div class="breadth-track">
            <span class="breadth-seg up" :style="{ width: breadthWidth(breadth.up) }"></span>
            <span class="breadth-seg flat" :style="{ width: breadthWidth(breadth.flat) }"></span>
            <span class="breadth-seg down" :style="{ width: breadthWidth(breadth.down) }"></span>
          </div>
          <div class="breadth-legend">
            <span><i class="dot dot-up"></i>上涨 <b class="up">{{ breadth.up }}</b></span>
            <span><i class="dot dot-down"></i>下跌 <b class="down">{{ breadth.down }}</b></span>
            <span><i class="dot dot-flat"></i>平盘 <b>{{ breadth.flat }}</b></span>
            <span>成交 <b>{{ yi(breadth.amount, 'yuan') }}</b></span>
          </div>
        </template>
        <div v-else class="market-card-note">
          本地面板暂无{{ breadthKind === 'hk' ? '港股' : '该类' }}数据（只覆盖 A 股与 ETF）
        </div>
      </div>

      <div class="panel market-card span-2">
        <div class="market-card-head">
          <h3>涨跌分布</h3>
          <span class="market-card-note">{{ data.as_of || '—' }}</span>
        </div>
        <div class="dist-bars">
          <div v-for="(item, index) in distribution" :key="item.label" class="dist-row">
            <span class="dist-label">{{ item.label }}</span>
            <span class="dist-bar">
              <i :class="index < 3 ? 'up' : index === 3 ? 'flat' : 'down'" :style="{ width: distWidth(item.count) }"></i>
            </span>
            <span class="dist-value mono">{{ item.count }}</span>
          </div>
        </div>
      </div>

      <div class="panel market-card span-2">
        <div class="market-card-head">
          <h3>行业资金流向（细分）</h3>
          <span class="market-card-note">
            {{ stream?.date || '—' }}
            <em v-if="stale(stream?.date)" class="stale-flag">滞后</em>
          </span>
        </div>
        <div class="sector-columns">
          <div>
            <div class="sector-col-title"><span>净流入</span><span>金额</span></div>
            <div v-for="(row, i) in stream?.top ?? []" :key="`in-${i}`" class="sector-row">
              <span class="sector-name" :title="row.name">{{ row.name }}</span>
              <span class="sector-pct up">{{ yi(row.net, 'wan') }}</span>
            </div>
            <div v-if="!stream?.top?.length" class="loading">暂无数据</div>
          </div>
          <div>
            <div class="sector-col-title"><span>净流出</span><span>金额</span></div>
            <div v-for="(row, i) in stream?.bottom ?? []" :key="`out-${i}`" class="sector-row">
              <span class="sector-name" :title="row.name">{{ row.name }}</span>
              <span class="sector-pct down">{{ yi(row.net, 'wan') }}</span>
            </div>
            <div v-if="!stream?.bottom?.length" class="loading">暂无数据</div>
          </div>
        </div>
      </div>

      <div class="panel market-card span-2">
        <div class="market-card-head">
          <h3>资金：主力 / 北向</h3>
          <span class="market-card-note">
            {{ money?.date || '—' }}
            <em v-if="stale(money?.date)" class="stale-flag">滞后</em>
          </span>
        </div>
        <div class="money-rows">
          <div class="money-row">
            <span class="money-label">主力净流入</span>
            <strong :class="tone(money?.net_mf_amount)">
              {{
                money?.net_mf_amount === null || money?.net_mf_amount === undefined
                  ? '—'
                  : yi(money?.net_mf_amount, 'wan')
              }}
            </strong>
            <em>全市场当日</em>
          </div>
          <div class="money-row">
            <span class="money-label">北向净流入</span>
            <strong :class="tone(north?.net)">
              {{ north?.net === null || north?.net === undefined ? '未披露' : yi(north.net, 'wan') }}
            </strong>
            <em>
              <template v-if="north?.hgt !== null && north?.hgt !== undefined">
                沪股通 {{ yi(north.hgt, 'wan') }} · 深股通 {{ yi(north.sgt, 'wan') }}
              </template>
              <template v-else>沪深港通</template>
            </em>
          </div>
        </div>
      </div>

      <div class="panel market-card span-2">
        <div class="market-card-head">
          <h3>板块领涨 / 领跌</h3>
          <div class="market-tabs">
            <button
              type="button"
              class="market-tab"
              :class="{ active: sectorLevel === '1' }"
              @click="sectorLevel = '1'"
            >
              申万一级
            </button>
            <button
              type="button"
              class="market-tab"
              :class="{ active: sectorLevel === '2' }"
              @click="sectorLevel = '2'"
            >
              二级
            </button>
          </div>
          <span class="market-card-note">
            {{ sectors?.date || '—' }} · {{ sectorBucket?.industries ?? sectors?.industries ?? '—' }} 个
            <em v-if="stale(sectors?.date)" class="stale-flag">滞后</em>
          </span>
        </div>
        <div v-if="sectors" class="sector-columns">
          <div>
            <div class="sector-col-title"><span>领涨</span><span>涨跌幅 / 成交额</span></div>
            <div v-for="(sector, i) in sectorTop" :key="`top-${i}`" class="sector-row">
              <span class="sector-name" :title="sector.name">{{ sector.name }}</span>
              <span class="sector-pct up">{{ pct(sector.pct_chg) }}</span>
              <span class="sector-amount">{{ yi(sector.amount, 'wan') }}</span>
            </div>
            <div v-if="!sectorTop.length" class="loading">暂无领涨板块</div>
          </div>
          <div>
            <div class="sector-col-title"><span>领跌</span><span>涨跌幅 / 成交额</span></div>
            <div v-for="(sector, i) in sectorBottom" :key="`bottom-${i}`" class="sector-row">
              <span class="sector-name" :title="sector.name">{{ sector.name }}</span>
              <span class="sector-pct down">{{ pct(sector.pct_chg) }}</span>
              <span class="sector-amount">{{ yi(sector.amount, 'wan') }}</span>
            </div>
            <div v-if="!sectorBottom.length" class="loading">暂无领跌板块</div>
          </div>
        </div>
        <div v-else class="loading">暂无板块数据</div>
      </div>

      <div class="panel market-card span-2 limit-ladder">
        <div class="market-card-head">
          <h3>涨停梯队 / 封板</h3>
          <span class="market-card-note">
            {{ limit?.date || '—' }}
            <em v-if="stale(limit?.date)" class="stale-flag">滞后</em>
          </span>
        </div>
        <div class="ladder-top">
          <div class="ladder-big">
            <strong class="up">{{ limit?.up ?? 0 }}</strong>
            <span>涨停</span>
            <strong class="down">{{ limit?.down ?? 0 }}</strong>
            <span>跌停</span>
          </div>
          <div class="ladder-big">
            <strong>{{ limit?.broken ?? 0 }}</strong>
            <span>炸板</span>
            <strong>{{ limit?.seal_rate ?? '—' }}%</strong>
            <span>封板率</span>
          </div>
        </div>
        <div class="ladder-bars">
          <div class="ladder-row">
            <span class="ladder-label">首板</span>
            <span class="ladder-bar"><i :style="{ width: ladderWidth(limit?.first, limit?.up) }"></i></span>
            <span class="ladder-value mono">{{ limit?.first ?? 0 }}</span>
          </div>
          <div class="ladder-row">
            <span class="ladder-label">2 板</span>
            <span class="ladder-bar"><i :style="{ width: ladderWidth(limit?.second, limit?.up) }"></i></span>
            <span class="ladder-value mono">{{ limit?.second ?? 0 }}</span>
          </div>
          <div class="ladder-row">
            <span class="ladder-label">3 板+</span>
            <span class="ladder-bar"><i :style="{ width: ladderWidth(limit?.third, limit?.up) }"></i></span>
            <span class="ladder-value mono">{{ limit?.third ?? 0 }}</span>
          </div>
        </div>
        <div class="market-card-note">
          最高连板 {{ limit?.height ?? '—' }} 板 ·
          封板率 = 涨停 /（涨停 + 炸板），越高说明情绪越稳
        </div>
      </div>

    </div>
  </template>

  <section v-else-if="loading" class="panel card empty">
    <div class="big">正在读取大盘数据…</div>
    <div>指数、涨跌家数、涨跌停、资金与热门股。</div>
  </section>

  <section v-else class="panel card empty">
    <div class="big">暂无大盘数据</div>
    <div>确认后端已同步行情后点击刷新。</div>
  </section>
</template>
