"""Application settings loaded from environment variables / .env."""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- App -----------------------------------------------------------------
    app_name: str = "LoopPilot"
    environment: str = "development"
    debug: bool = False
    host: str = "0.0.0.0"
    port: int = 8000
    log_level: str = "INFO"

    # --- Storage -------------------------------------------------------------
    database_url: str = "sqlite+aiosqlite:///./data/looppilot.db"
    artifacts_dir: Path = Path("./data/artifacts")
    uploads_dir: Path = Path("./data/uploads")
    max_download_bytes: int = 25_000_000

    # --- LLM provider --------------------------------------------------------
    llm_base_url: str = "https://api.deepseek.com"
    llm_api_key: str = ""
    llm_model: str = "deepseek-chat"
    llm_temperature: float = 0.0
    llm_timeout_seconds: float = 60.0
    llm_max_retries: int = 2
    llm_structured_mode: str = "json"
    llm_max_tokens: int | None = None
    llm_input_cost_per_mtok: float = 0.15
    llm_output_cost_per_mtok: float = 0.60
    # Optional stronger model for replanning/recovery decisions; empty disables escalation.
    llm_escalation_model: str = ""
    llm_escalation_input_cost_per_mtok: float | None = None
    llm_escalation_output_cost_per_mtok: float | None = None
    llm_user_agent: str = "looppilot/0.1"
    llm_session_id: str = ""

    # --- Budgets -------------------------------------------------------------
    default_max_iterations: int = 20
    default_max_retries_per_action: int = 2
    default_max_duration_seconds: float = 300.0
    default_max_tokens: int = 200_000
    default_max_cost_usd: float = 1.0
    default_max_consecutive_failures: int = 3
    retry_base_delay_seconds: float = 0.5

    # --- Browser -------------------------------------------------------------
    browser_headless: bool = True
    browser_timeout_ms: int = 15_000
    browser_slow_mo_ms: int = 0
    browser_viewport_width: int = 1280
    browser_viewport_height: int = 800
    browser_screenshots_enabled: bool = True

    # --- Safety --------------------------------------------------------------
    allowed_domains: str = "localhost,127.0.0.1"
    sensitive_action_patterns: str = (
        "buy,purchase,pay,checkout,place order,confirm order,delete,"
        "send,submit message,publish,transfer,change password,security settings"
    )
    approval_required_enabled: bool = True

    # --- Context limits ------------------------------------------------------
    max_observation_chars: int = 6000
    max_history_items: int = 12
    max_saved_results_in_prompt: int = 8

    # --- Fixture site & benchmarks ------------------------------------------
    fixture_base_url: str = "http://127.0.0.1:8100"
    fixture_port: int = 8100
    benchmark_trials: int = 3

    # --- Server --------------------------------------------------------------
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    worker_enabled: bool = True
    worker_concurrency: int = 1
    worker_lease_seconds: float = 60.0
    worker_poll_interval_seconds: float = 1.0

    # --- Security ------------------------------------------------------------
    # Optional API bearer token. Empty = authentication disabled (local development).
    api_auth_token: str = ""
    # Optional Fernet key for encrypting approval action payloads at rest.
    app_encryption_key: str = ""

    @property
    def allowed_domain_list(self) -> list[str]:
        return [d.strip().lower() for d in self.allowed_domains.split(",") if d.strip()]

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def sensitive_pattern_list(self) -> list[str]:
        return [p.strip().lower() for p in self.sensitive_action_patterns.split(",") if p.strip()]

    @property
    def artifacts_path(self) -> Path:
        return Path(self.artifacts_dir)

    @property
    def uploads_path(self) -> Path:
        return Path(self.uploads_dir)

    @property
    def escalation_model(self) -> str:
        return (self.llm_escalation_model or "").strip()

    @property
    def effective_worker_concurrency(self) -> int:
        return max(1, min(int(self.worker_concurrency or 1), 32))

    def escalation_pricing_rates(self) -> tuple[float, float]:
        input_rate = (
            self.llm_escalation_input_cost_per_mtok
            if self.llm_escalation_input_cost_per_mtok is not None
            else self.llm_input_cost_per_mtok
        )
        output_rate = (
            self.llm_escalation_output_cost_per_mtok
            if self.llm_escalation_output_cost_per_mtok is not None
            else self.llm_output_cost_per_mtok
        )
        return float(input_rate), float(output_rate)


@lru_cache
def get_settings() -> Settings:
    return Settings()
