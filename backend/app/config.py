"""Application configuration.

Credentials are read from environment variables or a local ``.env`` file.
The service is intended to run on localhost only.
"""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = PROJECT_ROOT / "backend"


class Settings(BaseSettings):
    host: str = "127.0.0.1"
    port: int = 8010

    database_path: str = str(PROJECT_ROOT / "data" / "personaltrading.db")
    market_db_path: str = str(PROJECT_ROOT / "data" / "market.duckdb")

    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-flash"

    tushare_token: str = ""
    tushare_base_url: str = "https://api.tushare.pro"
    sync_concurrency: int = 4
    sync_years: int = 10
    # Gateway asks for <=200 req/min; leave headroom for retries.
    tushare_rate_per_minute: int = 180

    # Multi-agent research
    agent_model: str = ""              # empty -> reuse deepseek_model
    agent_debate_rounds: int = 2
    agent_max_tokens: int = 1600
    agent_temperature: float = 0.25
    agent_timeout: float = 120.0

    # Paper books: catch up the latest close on startup (and retry if data is late).
    paper_catchup_on_start: bool = True
    paper_catchup_retries: int = 3
    paper_catchup_delay: float = 60.0
    paper_catchup_kick_seconds: float = 300.0

    # Memory retrieval (goat 3.1): as-of bounded, with an explicit window.
    memory_window_days: int = 180
    memory_topic_window_days: int = 365
    memory_topic_limit: int = 2
    memory_paper_window_days: int = 90
    memory_paper_limit: int = 3
    memory_strategy_limit: int = 4
    memory_block_chars: int = 900
    memory_peer_enabled: bool = False
    memory_peer_limit: int = 2

    # 策略淘汰开关：先默认关闭。关闭时 API 拒绝把策略改成 retired、
    # retire_batch.py 也拒绝执行；恢复（retired → candidate）始终允许。
    strategy_retire_enabled: bool = False

    # One-time operator policy, not a per-release approval. Disabled/no budget is fail-closed.
    compose_evolution_enabled: bool = False
    compose_evolution_policy: str = ""
    compose_evolution_policy_sha256: str = ""
    compose_evolution_monthly_calls: int = 0

    # 今日推荐的 Agent 层：对选股候选再做一次逐股甄别（买入/观察/放弃）。
    # 关掉或没有 key 时退回按名次出清单，并把「未评估」写进清单，不假装已经判断过。
    picks_agent_enabled: bool = True
    picks_agent_pool: int = 30          # 交给模型的候选只取前 N 只（前 3 条策略合计；2026-12-18 由 24 提到 30）
    picks_agent_batch: int = 8          # 每次调用最多几只，逐批校验
    picks_agent_timeout: float = 90.0
    # 清单规模：总共几只、单条策略最多几只、同行业最多几只。调大这三个数就能多出票，
    # 但单票参考仓位 = min(10%, 100%/数量)，票越多每只越轻。
    picks_max_total: int = 12
    picks_max_per_strategy: int = 8
    picks_max_per_industry: int = 4

    # Experience memory (P8-2): active cards only, small prompt budget.
    experience_limit: int = 2
    experience_topic_limit: int = 1
    experience_strategy_limit: int = 5
    experience_max_age_days: int = 180
    experience_block_chars: int = 300

    http_timeout: float = 12.0
    quote_ttl: int = 5
    kline_ttl: int = 300
    fundamentals_ttl: int = 3600

    model_config = SettingsConfigDict(
        env_prefix="PERSONALTRADING_",
        env_file=(PROJECT_ROOT / ".env", BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
