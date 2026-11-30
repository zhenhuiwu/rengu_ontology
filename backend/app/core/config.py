"""全局配置：统一从环境变量 / .env 读取（前缀 RENGU_）。"""

from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="RENGU_", env_file=".env", extra="ignore")

    env: Literal["dev", "test", "prod"] = "dev"
    app_name: str = "rengu_ontology backend"
    model_copy_workspace_pairs: list[tuple[int, int]] = Field(default_factory=list)
    agent_public_ontology_ids: list[Annotated[int, Field(gt=0, strict=True)]] = Field(default_factory=list)
    legacy_unscoped_ontology_ids: frozenset[Annotated[int, Field(gt=0, strict=True)]] = Field(default_factory=frozenset)
    # 接口前缀按模块：/api/<module>/v1（例如 /api/ontology/v1、/api/qa/v1），见 app/api.py
    api_prefix_template: str = "/api/{module}/v1"
    log_level: str = "INFO"

    # 元数据库（本系统自己的库）。PostgreSQL 先行；达梦/金仓以后通过 app/db/dialects 适配。
    database_url: str = "postgresql+asyncpg://rengu:rengu@127.0.0.1:5440/rengu"
    db_echo: bool = False
    db_pool_size: int = Field(10, ge=1, le=500)
    db_max_overflow: int = Field(10, ge=0, le=500)
    db_pool_timeout_s: float = Field(5, gt=0, le=60)
    qa_db_pool_size: int = Field(5, ge=1, le=500)
    qa_db_max_overflow: int = Field(5, ge=0, le=500)
    qa_db_pool_timeout_s: float = Field(5, gt=0, le=60)
    ready_timeout_s: float = Field(3, gt=0, le=30)
    function_jobs_enabled: bool = True
    goal_worker_concurrency: int = Field(4, ge=1, le=20)
    goal_read_limit: int = Field(512, ge=1, le=2_147_483_647)
    qa_auto_exploration_rounds: int = Field(24, ge=2)
    assistant_queue_concurrency: int = Field(4, ge=1, le=16)
    # 工程化默认：dev/test 保持兼容，prod 环境默认启用治理与行级最小权限（显式配置优先级最高）。
    governance_policy_enabled: bool | None = None
    row_level_default_deny: bool | None = None
    embedded_workers_enabled: bool = True
    # Windows launcher may hand its evaluation queue to a separately deployed consumer.
    packaged_qa_eval_enabled: bool | None = None
    # 生产多副本部署时设为 false，可将 mirror/cdc/functions/authoring/assistant_queue 全部解耦至独立 worker。
    api_background_loops_enabled: bool | None = None
    # 登录/改密持久限流参数（可按环境调优；test 环境默认不拦截，除非单测显式开启）。
    login_rate_limit_enabled: bool = True
    login_rate_limit_window_s: int = Field(900, ge=60, le=86400)
    login_rate_limit_ip_max: int = Field(20, ge=1, le=500)
    login_rate_limit_account_max: int = Field(10, ge=1, le=200)
    # 允许连接的大模型/外部推理主机白名单（逗号分隔，如 127.0.0.1,ollama.internal）。
    llm_allowed_hosts: str | None = None
    # 受信任反向代理 CIDR 列表（供 Uvicorn --forwarded-allow-ips 与部署模板使用）。
    trusted_proxies: str = "127.0.0.1,172.16.0.0/12"
    # 兼容现有模型环境变量，也可从本项目被忽略的 .env 读取。
    llm_api_key: SecretStr | None = Field(None, validation_alias="DASHSCOPE_API_KEY")
    qa_llm_provider: Literal["openai", "ollama"] = Field("openai", validation_alias="QA_LLM_PROVIDER")
    qa_llm_model: str | None = Field(None, validation_alias="QA_LLM_MODEL")
    qa_llm_fast_model: str | None = Field(None, validation_alias="QA_LLM_FAST_MODEL")
    qa_embedding_model: str | None = Field(None, validation_alias="QA_EMBEDDING_MODEL")
    qa_llm_base_url: str | None = Field(None, validation_alias="QA_LLM_BASE_URL")
    qa_llm_timeout_s: float | None = Field(None, validation_alias="QA_LLM_TIMEOUT_S")
    auto_llm_model: str | None = Field(None, validation_alias="AUTO_ONTOLOGY_LLM_MODEL")
    auto_llm_fast_model: str | None = Field(None, validation_alias="AUTO_ONTOLOGY_LLM_FAST_MODEL")
    auto_llm_provider: Literal["openai", "ollama"] = Field(
        "openai", validation_alias="AUTO_ONTOLOGY_LLM_PROVIDER"
    )
    auto_llm_base_url: str | None = Field(None, validation_alias="AUTO_ONTOLOGY_LLM_BASE_URL")
    auto_llm_timeout_s: float | None = Field(None, validation_alias="AUTO_ONTOLOGY_LLM_TIMEOUT_S")
    # Retained environment field. Event ingress uses API keys or the per-workspace token mapping.
    internal_event_token: SecretStr | None = None
    # JSON workspace-id -> token.
    internal_event_tokens: SecretStr | None = None
    rule_replay_signing_key: SecretStr | None = None
    ds_secret_key: SecretStr | None = None
    # Explicit opt-in plus per-system HTTP paths/credentials; only put real values in ignored .env.
    integration_real_connect: bool = False
    integration_adapters: SecretStr | None = None
    integration_probe_networks: str | None = None
    integration_ca_file: Path | None = None
    integration_local_demo: str | None = None
    event_delivery_http_enabled: bool = False
    event_delivery_routes: SecretStr | None = None
    # 问数 NL2SQL 执行用的只读库账号（api-index §1.4 硬规则；库层 default_transaction_read_only=on、
    # 只授权业务表）。不配置时网关拒绝执行，不回退到 database_url。
    qa_readonly_database_url: str | None = None
    # 只读引擎每个连接的 statement_timeout（毫秒），连接时设置（RENGU_QA_STATEMENT_TIMEOUT_MS）
    qa_statement_timeout_ms: int = 15000

    # 全站“数据截至”（前端 DATA_CUTOFF）。以后由数据同步任务写入，这里只是兜底值。
    data_cutoff: str = "2026-10-24 23:00"
    # 业务时区：所有对外展示的时间都按这个时区格式化
    display_tz: str = "Asia/Shanghai"
    # 仅 test 默认固定时间；开发服务默认真实时间，种子重放可显式冻结。
    fixed_now: datetime | None = None

    # Only isolated local test fixtures may explicitly opt into the old identity stub.
    test_identity_enabled: bool = False
    dev_user: str = Field(default="U010001")
    demo_admin_codes: list[str] = Field(default_factory=lambda: ["U010001"])
    auth_session_hours: int = Field(default=8, ge=1, le=24)
    # HTTPS enables Secure automatically; HTTP intranets can keep this false.
    auth_cookie_secure: bool = False
    auth_allowed_origins: list[str] = Field(default_factory=list)
    # 仅开发/内网演示：允许任意 http(s) Origin 登录与写请求，不再维护 IP 白名单。
    auth_allow_any_origin: bool = False

    # seed 数据目录：PDE 的 `npm run export-mock` 输出到 backend/seeds/json/<module>/
    seeds_json_dir: Path = Path(__file__).resolve().parents[2] / "seeds" / "json"
    # 后端补充的 seed（mock 里没有、只为满足外键等）：backend/seeds/extra/<module>/，is_seed=true
    seeds_extra_dir: Path = Path(__file__).resolve().parents[2] / "seeds" / "extra"

    # 快照 section 自动发现的包（load_sections 扫描 <包>.<模块>.sections）。只有测试会追加别的包
    section_packages: list[str] = Field(default_factory=lambda: ["app.modules"])

    # auto-ontology 问数底座（独立服务，只在内网，由我们的网关转发）
    auto_ontology_url: str | None = None

    @property
    def effective_fixed_now(self) -> datetime | None:
        if self.fixed_now is not None:
            return self.fixed_now
        return DEV_FIXED_NOW if self.env == "test" else None

    @property
    def effective_governance_enabled(self) -> bool:
        if self.governance_policy_enabled is not None:
            return bool(self.governance_policy_enabled)
        return self.env == "prod"

    @property
    def effective_row_level_default_deny(self) -> bool:
        if self.row_level_default_deny is not None:
            return bool(self.row_level_default_deny)
        return self.env == "prod"

    @property
    def effective_api_background_loops_enabled(self) -> bool:
        if self.api_background_loops_enabled is not None:
            return bool(self.api_background_loops_enabled)
        if self.env == "prod" and not self.embedded_workers_enabled:
            return False
        return True


# 前端 mock 的“现在”：2026-10-25 15:42 北京时间
DEV_FIXED_NOW = datetime.fromisoformat("2026-10-25T15:42:00+08:00")


@lru_cache
def get_settings() -> Settings:
    return Settings()


def api_prefix(module: str) -> str:
    """模块接口前缀，例如 api_prefix("ontology") == "/api/ontology/v1"。"""
    return get_settings().api_prefix_template.format(module=module)
