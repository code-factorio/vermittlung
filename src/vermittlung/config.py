"""Environment-backed settings. Nothing secret belongs in the database."""

from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Process configuration. A missing API key selects the unclear classifier."""

    model_config = SettingsConfigDict(
        env_prefix="VERMITTLUNG_",
        extra="ignore",
    )

    database: Path = Path("bus.db")
    tick_interval_seconds: float = 30.0
    batch_cap: int = 50
    iteration_cap: int = 8
    gate_sample_rate: float = 0.0
    classifier_concurrency: int = 4
    assemble_char_budget: int = 24_000

    github_token: str | None = None
    github_repos: str = ""
    github_lookback_seconds: int = 3600
    github_webhook_secret: str | None = None
    github_api_url: str = "https://api.github.com"

    openai_api_key: str | None = None
    classifier_model: str = "gpt-4o-mini"
    classifier_base_url: str = "https://api.openai.com/v1"

    rp_bin: str = "rp"
    rp_actor: str = "user/vermittlung"
    rp_cwd: Path | None = None

    runner_cmd: str = ""
    planner_cmd: str = ""

    escalation_path: Path = Path("escalations.jsonl")
    listen: str | None = None
    max_effect_attempts: int = 5

    fact_map_json: str = ""

    def github_repo_list(self) -> tuple[str, ...]:
        return tuple(item.strip() for item in self.github_repos.split(",") if item.strip())

    def lock_path(self) -> Path:
        return Path(str(self.database) + ".tick.lock")


def load_settings(**overrides: object) -> Settings:
    """Build settings, applying explicit overrides after the environment."""
    return Settings(**overrides)  # type: ignore[arg-type]
