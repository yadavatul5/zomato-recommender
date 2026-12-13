import logging

import pytest
from fastapi.testclient import TestClient

from app.catalog.store import CatalogStore
from app.config import Settings
from app.main import create_app
from app.recommend.llm import LLMConfigError, LLMRateLimitError, LLMUpstreamError
from app.recommend.prompt import LLMRankingItem, LLMRecommendationOutput

SECRET = "gsk_sentinel_secret_key"


class FakeLLM:
    def __init__(self, output=None, error=None):
        self.output = output
        self.error = error
        self.calls = 0

    async def rank(self, messages, response_schema):
        self.calls += 1
        if self.error:
            raise self.error
        return self.output


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch, tmp_path):
    for name in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)


def make_client(catalog_path, llm=None, **settings_kw):
    app = create_app(Settings(catalog_path=catalog_path, **settings_kw), llm_client=llm)
    return TestClient(app)


def good_output(catalog_path):
    store = CatalogStore.from_parquet(catalog_path)
    rid = next(r.id for r in store.by_id.values() if r.name == "Jalsa")
    return rid, LLMRecommendationOutput(
        summary="A fine pick.",
        rankings=[
            LLMRankingItem(id=rid, explanation="Jalsa is rated 4.1 by 775 voters.")
        ],
    )


# ---------------------------------------------------------------- validation (422)


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"location": "   ", "cuisine": ""},
        {"budget": "low"},
        {"location": "Banashankari", "additional_preferences": "x" * 501},
        {"location": "Banashankari", "min_rating": 5.1},
        {"location": "Banashankari", "min_rating": -0.1},
        {"location": "Banashankari", "budget": "luxury"},
        {"location": "Banashankari", "max_cost": 0},
        {"location": "Banashankari", "max_cost": -100},
        {"location": "Banashankari", "limit": 0},
        {"location": "Banashankari", "limit": 6},
    ],
)
def test_invalid_requests_return_422(catalog_path, body):
    llm = FakeLLM()
    with make_client(catalog_path, llm) as client:
        res = client.post("/api/recommendations", json=body)
    assert res.status_code == 422
    assert llm.calls == 0


def test_malformed_json_returns_422(catalog_path):
    with make_client(catalog_path, FakeLLM()) as client:
        res = client.post(
            "/api/recommendations", content=b"{nope", headers={"content-type": "application/json"}
        )
    assert res.status_code == 422


# ---------------------------------------------------------------- success paths (200)


def test_happy_path_returns_grounded_payload(catalog_path):
    rid, output = good_output(catalog_path)
    llm = FakeLLM(output)
    with make_client(catalog_path, llm) as client:
        res = client.post(
            "/api/recommendations",
            json={"location": " Banashankari ", "cuisine": "Chinese", "limit": 1},
        )
    assert res.status_code == 200
    body = res.json()
    assert set(body) == {"summary", "recommendations", "meta"}
    assert body["summary"] == "A fine pick."
    [item] = body["recommendations"]
    assert item["id"] == rid
    assert item["name"] == "Jalsa"
    assert item["rating"] == 4.1 and item["votes"] == 775 and item["cost_for_two"] == 800
    assert item["explanation_source"] == "model"
    assert body["meta"]["filters_applied"]["location"] == "Banashankari"  # stripped
    assert body["meta"]["explanations_replaced"] == 0
    assert res.headers["x-request-id"]
    assert llm.calls == 1


def test_defaults_apply_when_only_cuisine_given(catalog_path):
    _, output = good_output(catalog_path)
    with make_client(catalog_path, FakeLLM(output)) as client:
        res = client.post("/api/recommendations", json={"cuisine": "Chinese"})
    assert res.status_code == 200
    assert res.json()["meta"]["filters_applied"]["min_rating"] == 0


def test_no_matches_is_200_without_llm_call(catalog_path):
    llm = FakeLLM()
    with make_client(catalog_path, llm) as client:
        res = client.post(
            "/api/recommendations", json={"location": "Banashankari", "min_rating": 5.0}
        )
    assert res.status_code == 200
    body = res.json()
    assert body["recommendations"] == []
    assert body["meta"]["reason"] == "no_matches"
    assert llm.calls == 0


def test_ungrounded_explanation_is_replaced(catalog_path):
    rid, _ = good_output(catalog_path)
    bad = LLMRecommendationOutput(
        summary="Ok.", rankings=[LLMRankingItem(id=rid, explanation="Rated 4.9 by 99999 people.")]
    )
    with make_client(catalog_path, FakeLLM(bad)) as client:
        res = client.post("/api/recommendations", json={"location": "Banashankari", "limit": 1})
    body = res.json()
    assert res.status_code == 200
    assert body["recommendations"][0]["explanation_source"] == "fallback"
    assert body["meta"]["explanations_replaced"] == 1


# ---------------------------------------------------------------- errors (502 / 503)


def test_502_when_llm_settings_missing(catalog_path):
    with make_client(catalog_path) as client:  # no llm injected, no LLM_* env
        res = client.post("/api/recommendations", json={"location": "Banashankari"})
        assert res.status_code == 502
        assert res.json() == {"detail": "Recommendations are temporarily unavailable."}
        assert client.get("/api/meta").status_code == 200  # the rest of the app still works


@pytest.mark.parametrize(
    "error", [LLMUpstreamError("raw provider body secret"), LLMConfigError("missing")]
)
def test_502_on_llm_failure_without_leaking_details(catalog_path, error):
    with make_client(catalog_path, FakeLLM(error=error)) as client:
        res = client.post("/api/recommendations", json={"location": "Banashankari"})
    assert res.status_code == 502
    assert res.json() == {"detail": "Recommendations are temporarily unavailable."}
    assert "secret" not in res.text


def test_503_with_retry_after_when_llm_quota_is_used_up(catalog_path):
    llm = FakeLLM(error=LLMRateLimitError("quota", retry_after=42))
    with make_client(catalog_path, llm) as client:
        res = client.post("/api/recommendations", json={"location": "Banashankari"})
    assert res.status_code == 503
    assert res.headers["retry-after"] == "42"
    assert "42 seconds" in res.json()["detail"]
    assert res.headers["x-request-id"]


def test_503_without_retry_after_when_quota_wait_unknown(catalog_path):
    llm = FakeLLM(error=LLMRateLimitError("too big", retry_after=None))
    with make_client(catalog_path, llm) as client:
        res = client.post("/api/recommendations", json={"location": "Banashankari"})
    assert res.status_code == 503
    assert "retry-after" not in res.headers


def test_503_when_catalog_unloaded(catalog_path):
    app = create_app(Settings(catalog_path=catalog_path), llm_client=FakeLLM())
    client = TestClient(app)  # no context manager: lifespan never ran, nothing loaded
    res = client.post("/api/recommendations", json={"location": "Banashankari"})
    assert res.status_code == 503
    assert client.get("/health").json() == {"status": "ok", "catalog_loaded": False}


# ---------------------------------------------------------------- end-to-end quota guard


def test_http_layer_with_real_client_never_exceeds_local_limits(catalog_path, monkeypatch):
    """Real OpenAICompatibleLLMClient behind the API: the 3rd call in a minute is refused
    locally (503 + Retry-After) and never reaches the provider."""
    import json

    import httpx

    import app.main as main_mod
    from app.recommend.llm import OpenAICompatibleLLMClient

    hits = []

    def provider(request: httpx.Request) -> httpx.Response:
        hits.append(request)
        content = json.dumps({"summary": "S.", "rankings": []})
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                "usage": {"total_tokens": 900},
            },
        )

    http = httpx.AsyncClient(transport=httpx.MockTransport(provider))

    class PatchedClient(OpenAICompatibleLLMClient):
        def __init__(self, settings):
            super().__init__(settings, http)

    monkeypatch.setattr(main_mod, "OpenAICompatibleLLMClient", PatchedClient)
    with make_client(
        catalog_path,
        llm_base_url="https://api.groq.com/openai/v1",
        llm_api_key=SECRET,
        llm_model="openai/gpt-oss-120b",
        llm_rpm_limit=2,
        llm_rate_limit_max_wait_seconds=0,
        recommendation_cache_ttl_seconds=0,
    ) as client:
        statuses = [
            client.post("/api/recommendations", json={"location": "Banashankari"}).status_code
            for _ in range(3)
        ]
        blocked = client.post("/api/recommendations", json={"location": "Banashankari"})
    assert statuses == [200, 200, 503]
    assert blocked.status_code == 503 and int(blocked.headers["retry-after"]) > 0
    assert len(hits) == 2


# ---------------------------------------------------------------- logging


def test_logs_request_id_and_truncated_preferences_but_no_secrets(catalog_path, caplog):
    rid, output = good_output(catalog_path)
    long_text = "quiet dinner " * 20
    caplog.set_level(logging.INFO, logger="app")
    with make_client(catalog_path, FakeLLM(output), llm_api_key=SECRET) as client:
        res = client.post(
            "/api/recommendations",
            json={"location": "Banashankari", "additional_preferences": long_text},
        )
    request_id = res.headers["x-request-id"]
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert f"request_id={request_id}" in text
    assert "latency_ms=" in text and "candidates=" in text and "relaxations=" in text
    assert long_text not in text  # truncated
    assert long_text[:80] in text
    assert SECRET not in text


def test_failure_log_names_error_class_only(catalog_path, caplog):
    caplog.set_level(logging.INFO, logger="app")
    err = LLMUpstreamError("provider body: super-secret-detail")
    with make_client(catalog_path, FakeLLM(error=err)) as client:
        client.post("/api/recommendations", json={"location": "Banashankari"})
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "error=LLMUpstreamError" in text and "status=502" in text
    assert "super-secret-detail" not in text
