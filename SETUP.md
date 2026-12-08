# 本地部署

本文面向希望在自己的电脑上运行 **Agent RSI for Trade** 的用户。只想了解功能，可先看 [项目介绍](README.md) 或 [使用指南](USAGE.md)。

### 前置条件

- Windows 10/11（macOS / Linux 亦可）、**Python 3.11+**、**Node.js 20+**
- 磁盘约 **6 GB**（市场面板 5.16 GB + 数据库与缓存）
- 一个 DeepSeek API Key（不填也能用行情与选股，AI 功能会提示不可用）
- 可选：Tushare Pro token（有 token 才能下全量十年历史；没有就用新浪，约 4 年）

### 1. 后端（约 3 分钟）

```powershell
cd PersonalTrading

python -m venv .venv
.venv\Scripts\Activate.ps1        # macOS / Linux: source .venv/bin/activate

pip install -r backend/requirements.txt
copy .env.example .env            # macOS / Linux: cp .env.example .env
```

如需使用 AI 分析功能，编辑 `.env` 并填入自己的模型密钥：

```dotenv
PERSONALTRADING_DEEPSEEK_API_KEY=sk-...
```

### 2. 首次初始化数据

```powershell
# 不填 Tushare token 也能跑：日历 + 列表 + 当日全市场截面 + 增量历史（新浪，约 4 年）
python scripts/sync_market.py all

# 有 Tushare token：全量回填十年历史（可中断，重跑自动续传；受每日配额限制，可能要跨天）
python scripts/sync_market.py plan --years 10
python scripts/sync_market.py backfill --years 10
```

### 3. 启动后端

```powershell
python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8010 --reload
# 或：scripts\start_backend.ps1（开发默认 --reload；后台运行用 -NoReload）
```

开发时默认热重载：改 `backend/` 下的代码，服务会自动重启并加载新路由；跑周度任务/长期后台进程时加 `-NoReload` 或去掉 `--reload`，避免行情库被占用时反复重启。

打开 <http://127.0.0.1:8010/docs> 能看到接口文档即成功。

### 4. 启动前端

```powershell
cd frontend
npm install
npm run dev
# 或：scripts\start_frontend.ps1
```

打开 <http://127.0.0.1:5173>。

### 5. 五分钟上手

1. 左侧「自选」→ 搜索 `000001` 或「平安银行」→ 加入自选；
2. 点这一行进入详情：看分时 / K 线 / 指标 / 基本面；
3. 点「开始推演」，等 2–3 分钟，读一份完整报告（含目标价、止损、仓位、决策体检）；
4. 「策略实验室」→ 选股 tab 输入「市盈率低于30、ROE大于15%、20日主力净流入为正」→ 结果右上角「用这些条件回测」；
5. 「运维」→ 数据健康，确认各表最新日期正常。

---

## 示例数据（换机开发）

不想先跑一遍十年回填，可以先用一份 30 天的样本面板把项目跑起来。样本发布在 **`data-sample` 分支**（不占 `main` 历史）：

```powershell
git fetch origin data-sample
git checkout origin/data-sample -- data/market.duckdb
```

样本区间 **2026-10-28 → 2026-11-27**（30 天）：41 张表、约 126 万行 / 63 MB，含日线、复权、估值、资金、筹码、两融、涨跌停、指数、申万与选股快照，不含 `stk_surv`；长窗口指标会缺数据，回测只有 1–2 期，只够验证流程。完整说明见分支里的 `SAMPLE-DATA.md`。

自己重新导出任意窗口：

```powershell
python scripts/export_sample.py --days 30
```

完整说明见分支里的 `SAMPLE-DATA.md`。
