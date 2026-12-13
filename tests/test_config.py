from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings

ENV_VARS = [
    "DATASET_ID",
    "DATASET_REVISION",
    "CATALOG_PATH",
    "BUDGET_LOW_MAX",
    "BUDGET_MEDIUM_MAX",
    "LLM_BASE_URL",
    "LLM_API_KEY",
    "LLM_MODEL",
    "LLM_TIMEOUT_SECONDS",
    "LLM_OVERALL_DEADLINE_SECONDS",
    "LLM_RESPONSE_FORMAT",
    "LLM_REASONING_EFFORT",
    "LLM_MAX_TOKENS",
    "LLM_RPM_LIMIT",
    "LLM_RPD_LIMIT",
    "LLM_TPM_LIMIT",
    "LLM_TPD_LIMIT",
    "LLM_RATE_LIMIT_MAX_WAIT_SECONDS",
    "LLM_MAX_PROMPT_TOKENS",
    "RECOMMENDATION_CACHE_TTL_SECONDS",
    "RECOMMENDATION_CACHE_MAX_ENTRIES",
    "SHORTLIST_SIZE",
    "RESULT_LIMIT",
]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for name in ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    # Run in an empty dir so a developer's real .env is never picked up.
    monkeypatch.chdir(tmp_path)


def test_defaults():
    s = Settings()
    assert s.dataset_id == "ManikaSaini/zomato-restaurant-recommendation"
    assert s.dataset_revision is None
    assert s.catalog_path == Path("data/catalog.parquet")
    assert s.budget_low_max == 499
    assert s.budget_medium_max == 1499
    assert s.llm_base_url is None
    assert s.llm_api_key is None
    assert s.llm_model is None
    assert s.llm_timeout_seconds == 20
    assert s.llm_overall_deadline_seconds == 45
    assert s.llm_response_format == "json_schema"
    assert s.llm_reasoning_effort is None
    assert s.llm_max_tokens == 1536
    assert (s.llm_rpm_limit, s.llm_rpd_limit) == (30, 1000)
    assert (s.llm_tpm_limit, s.llm_tpd_limit) == (8000, 200_000)
    assert s.shortlist_size == 20
    assert s.result_limit == 5
    assert s.llm_configured is False


def test_env_var_override(monkeypatch):
    monkeypatch.setenv("BUDGET_LOW_MAX", "300")
    monkeypatch.setenv("SHORTLIST_SIZE", "10")
    s = Settings()
    assert s.budget_low_max == 300
    assert s.shortlist_size == 10


def test_dotenv_override(tmp_path):
    (tmp_path / ".env").write_text(
        "DATASET_REVISION=abc123\nCATALOG_PATH=custom/cat.parquet\nBUDGET_MEDIUM_MAX=2000\n"
    )
    s = Settings()
    assert s.dataset_revision == "abc123"
    assert s.catalog_path == Path("custom/cat.parquet")
    assert s.budget_medium_max == 2000


def test_blank_values_are_unset(tmp_path):
    (tmp_path / ".env").write_text("LLM_BASE_URL=\nLLM_API_KEY=\nLLM_MODEL=\nDATASET_REVISION=\n")
    s = Settings()
    assert s.llm_base_url is None
    assert s.llm_api_key is None
    assert s.llm_model is None
    assert s.dataset_revision is None
    assert s.llm_configured is False


@pytest.mark.parametrize(
    ("low", "medium"),
    [(0, 1499), (-5, 100), (500, 500), (1500, 1499)],
)
def test_invalid_budget_thresholds(monkeypatch, low, medium):
    monkeypatch.setenv("BUDGET_LOW_MAX", str(low))
    monkeypatch.setenv("BUDGET_MEDIUM_MAX", str(medium))
    with pytest.raises(ValidationError):
        Settings()


def test_llm_configured(monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("LLM_MODEL", "some-model")
    assert Settings().llm_configured is False  # key missing
    monkeypatch.setenv("LLM_API_KEY", "sk-secret-value")
    assert Settings().llm_configured is True


def test_secret_redaction(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "sk-secret-value")
    s = Settings()
    assert "sk-secret-value" not in repr(s)
    assert "sk-secret-value" not in str(s)
    assert "sk-secret-value" not in repr(s.llm_api_key)
    assert s.llm_api_key.get_secret_value() == "sk-secret-value"


def test_llm_tuning_overrides(monkeypatch):
    monkeypatch.setenv("LLM_RESPONSE_FORMAT", "json_object")
    monkeypatch.setenv("LLM_REASONING_EFFORT", "low")
    monkeypatch.setenv("LLM_MAX_TOKENS", "1024")
    s = Settings()
    assert s.llm_response_format == "json_object"
    assert s.llm_reasoning_effort == "low"
    assert s.llm_max_tokens == 1024


def test_invalid_response_format_rejected(monkeypatch):
    monkeypatch.setenv("LLM_RESPONSE_FORMAT", "xml")
    with pytest.raises(ValidationError):
        Settings()


def test_single_request_must_fit_token_budget(monkeypatch):
    monkeypatch.setenv("LLM_MAX_TOKENS", "5000")  # 3500 prompt + 5000 > 8000 TPM
    with pytest.raises(ValidationError, match="LLM_TPM_LIMIT"):
        Settings()
    monkeypatch.setenv("LLM_TPM_LIMIT", "0")  # limit disabled -> no constraint
    assert Settings().llm_max_tokens == 5000
