<script setup lang="ts">
withDefaults(
  defineProps<{
    scope?: 'factor' | 'portfolio' | 'both'
  }>(),
  { scope: 'factor' },
)
</script>

<template>
  <details class="metric-help">
    <summary>指标说明</summary>

    <div class="metric-help-body">
      <template v-if="scope !== 'portfolio'">
        <h4>IC：因子排名和未来收益排名有多像</h4>
        <p>
          把股票按因子值排一次名，再按未来收益排一次名，看两个排名有多相似：
          <strong>+1</strong> 同序，<strong>0</strong> 无关，<strong>-1</strong> 反序。
        </p>
        <table>
          <thead>
            <tr><th>IC 绝对值</th><th>通俗理解</th></tr>
          </thead>
          <tbody>
            <tr><td>0 ～ 0.02</td><td>基本是噪音</td></tr>
            <tr><td>0.02 ～ 0.05</td><td>很弱的规律，适合和其他因子组合</td></tr>
            <tr><td>0.05 ～ 0.10</td><td>有一定区分度</td></tr>
            <tr><td>0.10 以上</td><td>比较强，但要警惕过拟合</td></tr>
          </tbody>
        </table>
        <p class="metric-help-note">
          IC = 0.05 不是“准确率 5%”，只是排序有一点点一致性；5,000 只股票一起看才可能有统计价值。
        </p>

        <h4>另外三个数字</h4>
        <ul>
          <li><strong>ICIR</strong> = IC 均值 ÷ IC 波动；小于 0.1 基本是噪音，0.3 以上算比较稳。</li>
          <li><strong>t 值</strong> = IC 均值离 0 有几个标准误；|t| 小于 2 不要下结论，3 以上较可信。</li>
          <li><strong>分层价差</strong> = 按因子分 5 组，第 5 组减第 1 组的平均未来收益；正数且大致单调才算有效。</li>
        </ul>
      </template>

      <template v-if="scope !== 'factor'">
        <h4>组合指标</h4>
        <ul>
          <li><strong>总收益 / CAGR</strong>：累计涨跌 / 折算成年化。</li>
          <li><strong>超额</strong>：相对沪深300 的年化超额，正数才说明跑赢基准。</li>
          <li><strong>Sharpe</strong>：每承担一份波动换来多少收益，1 以上算不错。</li>
          <li><strong>最大回撤</strong>：历史最高点到最低点的最大跌幅，越接近 0 越好。</li>
          <li><strong>换手</strong>：每次调仓换掉多少仓位，越高成本越大。</li>
        </ul>
        <p class="metric-help-note">
          回测是历史观察，不是未来承诺；还要看样本外、成本和容量。
        </p>
      </template>
    </div>
  </details>
</template>

<style scoped>
.metric-help {
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--bg-soft);
  padding: 8px 12px;
  font-size: 12px;
  color: var(--text-soft);
}
.metric-help summary {
  cursor: pointer;
  color: var(--text);
  font-weight: 600;
  user-select: none;
}
.metric-help-body {
  margin-top: 8px;
  line-height: 1.65;
  color: var(--text-soft);
  background: var(--bg-soft);
}
.metric-help-body h4 {
  margin: 10px 0 4px;
  color: var(--text);
  font-size: 13px;
}
.metric-help-body p {
  margin: 4px 0;
}
.metric-help-body ul {
  margin: 4px 0 4px 18px;
  padding: 0;
}
.metric-help-body table {
  width: 100%;
  border-collapse: collapse;
  margin: 6px 0;
  background: var(--bg-soft);
}
.metric-help-body th,
.metric-help-body td {
  border: 1px solid var(--border);
  padding: 4px 8px;
  text-align: left;
}
.metric-help-body th {
  background: var(--panel-2);
  color: var(--muted);
  font-weight: 500;
}
.metric-help-body td {
  background: var(--bg-soft);
  color: var(--text-soft);
}
.metric-help-note {
  color: var(--muted);
  border-left: 2px solid var(--border);
  padding-left: 8px;
}
</style>
