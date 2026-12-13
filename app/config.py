"""Typed environment configuration shared by every module."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ResponseFormat = Literal["json_schema", "json_object", "none"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    dataset_id: str = "ManikaSaini/zomato-restaurant-recommendation"
    dataset_revision: str | None = None
    catalog_path: Path = Path("data/catalog.parquet")
    # Comma-separated browser origins allowed to call the API. "*" allows the
    # Render frontend, including preview URLs. No cookies are used.
    cors_origins: str = "*"

    @property
    def cors_origin_list(self) -> list[str]:
        raw = self.cors_origins.strip()
        if not raw or raw == "*":
            return ["*"]
        return [part.strip() for part in raw.split(",") if part.strip()]

    budget_low_max: int = 499
    budget_medium_max: int = 1499

    # LLM provider: Groq via its OpenAI-compatible endpoint
    # (https://api.groq.com/openai/v1) with openai/gpt-oss-120b.
    llm_base_url: str | None = None
    llm_api_key: SecretStr | None = None
    llm_model: str | None = None
    llm_timeout_seconds: float = Field(default=20, gt=0)
    llm_overall_deadline_seconds: float = Field(default=45, gt=0)
    llm_response_format: ResponseFormat = "json_schema"
    llm_reasoning_effort: str | None = None
    # Kept modest on purpose: the provider's tokens-per-minute budget is charged for
    # prompt + max_tokens up front (Groq free tier: 8K TPM for openai/gpt-oss-120b).
    llm_max_tokens: int = Field(default=1536, ge=1)

    # Provider quotas (Groq free tier, openai/gpt-oss-120b). 0 disables a limit.
    llm_rpm_limit: int = Field(default=30, ge=0)
    llm_rpd_limit: int = Field(default=1000, ge=0)
    llm_tpm_limit: int = Field(default=8000, ge=0)
    llm_tpd_limit: int = Field(default=200_000, ge=0)
    # Longest we will queue a request waiting for quota before failing fast.
    llm_rate_limit_max_wait_seconds: float = Field(default=15, ge=0)
    # Candidates are trimmed (worst-scored first) until the prompt fits this estimate.
    llm_max_prompt_tokens: int = Field(default=3500, ge=1)
    # Identical requests are served from memory to save quota (0 disables).
    recommendation_cache_ttl_seconds: float = Field(default=600, ge=0)
    recommendation_cache_max_entries: int = Field(default=256, ge=1)

    shortlist_size: int = Field(default=20, ge=1)
    result_limit: int = Field(default=5, ge=1, le=5)

    @field_validator(
        "dataset_revision",
        "llm_base_url",
        "llm_api_key",
        "llm_model",
        "llm_reasoning_effort",
        mode="before",
    )
    @classmethod
    def _blank_to_none(cls, value: Any) -> Any:
        """Treat empty/whitespace values (e.g. `LLM_API_KEY=` in .env) as unset."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _check_budget_thresholds(self) -> Settings:
        if not 0 < self.budget_low_max < self.budget_medium_max:
            raise ValueError(
                "Budget thresholds must satisfy 0 < BUDGET_LOW_MAX < BUDGET_MEDIUM_MAX "
                f"(got {self.budget_low_max} and {self.budget_medium_max})"
            )
        return self

    @model_validator(mode="after")
    def _check_token_budget(self) -> Settings:
        """A single request must always fit inside the per-minute token budget."""
        if self.llm_tpm_limit and self.llm_max_prompt_tokens + self.llm_max_tokens > (
            self.llm_tpm_limit
        ):
            raise ValueError(
                "LLM_MAX_PROMPT_TOKENS + LLM_MAX_TOKENS "
                f"({self.llm_max_prompt_tokens} + {self.llm_max_tokens}) exceeds "
                f"LLM_TPM_LIMIT ({self.llm_tpm_limit}); lower one of them."
            )
        return self

    @property
    def llm_configured(self) -> bool:
        """True when base URL, API key, and model are all non-empty."""
        return bool(
            self.llm_base_url
            and self.llm_model
            and self.llm_api_key
            and self.llm_api_key.get_secret_value()
        )
