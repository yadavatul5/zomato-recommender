import asyncio
import json
import logging

import httpx
import pytest

from app.config import Settings
from app.recommend.llm import (
    LLMConfigError,
    LLMRateLimitError,
    LLMUpstreamError,
    OpenAICompatibleLLMClient,
    chat_completions_url,
    parse_llm_content,
)
from app.recommend.prompt import RESPONSE_SCHEMA

KEY = "gsk_sentinel_secret_key"
GOOD = {"summary": "Two places.", "rankings": [{"id": "r00001", "explanation": "Nice."}]}
MESSAGES = [{"role": "system", "content": "sys"}, {"role": "user", "content": "usr"}]


def settings(**kw) -> Settings:
    base = {
        "llm_base_url": "https://api.groq.com/openai/v1",
        "llm_api_key": KEY,
        "llm_model": "openai/gpt-oss-120b",
    }
    base.update(kw)
    return Settings(_env_file=None, **base)


def completion(content, finish_reason="stop", **message):
    return {
        "choices": [
            {"message": {"content": content, **message}, "finish_reason": finish_reason}
        ]
    }


class Recorder:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        status, body, *rest = item
        headers = rest[0] if rest else {}
        if isinstance(body, str):
            return httpx.Response(status, text=body, headers=headers)
        return httpx.Response(status, json=body, headers=headers)

    def bodies(self):
        return [json.loads(r.content) for r in self.requests]


def make_client(recorder, **kw):
    sleeps: list[float] = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    http = httpx.AsyncClient(transport=httpx.MockTransport(recorder))
    client = OpenAICompatibleLLMClient(settings(**kw), http, sleep=fake_sleep)
    client.sleeps = sleeps
    return client


async def rank(client):
    return await client.rank(MESSAGES, RESPONSE_SCHEMA)


async def test_success_and_request_shape():
    rec = Recorder((200, completion(json.dumps(GOOD))))
    out = await rank(make_client(rec, llm_reasoning_effort="low"))
    assert out.rankings[0].id == "r00001"
    request = rec.requests[0]
    assert str(request.url) == "https://api.groq.com/openai/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    body = rec.bodies()[0]
    assert body["model"] == "openai/gpt-oss-120b"
    assert body["temperature"] == 0.2
    assert body["max_tokens"] == 1536
    assert body["reasoning_effort"] == "low"
    assert body["messages"] == MESSAGES
    fmt = body["response_format"]
    assert fmt["type"] == "json_schema"
    assert fmt["json_schema"]["strict"] is True
    assert fmt["json_schema"]["schema"] == RESPONSE_SCHEMA


async def test_response_format_modes():
    rec = Recorder((200, completion(json.dumps(GOOD))))
    await rank(make_client(rec, llm_response_format="json_object"))
    body = rec.bodies()[0]
    assert body["response_format"] == {"type": "json_object"}
    assert body["model"] == "openai/gpt-oss-120b"
    assert "reasoning_effort" not in body

    rec = Recorder((200, completion(json.dumps(GOOD))))
    await rank(make_client(rec, llm_response_format="none"))
    assert "response_format" not in rec.bodies()[0]


@pytest.mark.parametrize(
    ("base", "expected"),
    [
        ("https://api.groq.com/openai/v1", "https://api.groq.com/openai/v1/chat/completions"),
        ("https://api.groq.com/openai/v1/", "https://api.groq.com/openai/v1/chat/completions"),
        (
            "https://api.groq.com/openai/v1/chat/completions",
            "https://api.groq.com/openai/v1/chat/completions",
        ),
    ],
)
def test_url_normalization(base, expected):
    assert chat_completions_url(base) == expected


@pytest.mark.parametrize("bad", ["localhost:8080", "ftp://x", "not a url"])
def test_invalid_base_url(bad):
    with pytest.raises(LLMConfigError):
        chat_completions_url(bad)


@pytest.mark.parametrize("status", [429, 500, 503])
async def test_retries_once_then_succeeds(status):
    rec = Recorder((status, {"error": "x"}), (200, completion(json.dumps(GOOD))))
    client = make_client(rec)
    assert (await rank(client)).summary == "Two places."
    assert len(rec.requests) == 2


async def test_short_retry_after_is_honoured():
    rec = Recorder((429, {}, {"retry-after": "2"}), (200, completion(json.dumps(GOOD))))
    client = make_client(rec)
    await rank(client)
    assert 2.0 in client.sleeps
    assert len(rec.requests) == 2


async def test_long_retry_after_fails_fast_without_retry():
    rec = Recorder((429, {}, {"retry-after": "120"}), (200, completion(json.dumps(GOOD))))
    with pytest.raises(LLMRateLimitError) as exc_info:
        await rank(make_client(rec))
    assert exc_info.value.retry_after == 120
    assert len(rec.requests) == 1  # no wasted second request


async def test_server_errors_twice_raise():
    rec = Recorder((500, {}), (502, {}))
    with pytest.raises(LLMUpstreamError, match="HTTP 502"):
        await rank(make_client(rec))
    assert len(rec.requests) == 2


async def test_network_error_retried_once():
    rec = Recorder(httpx.ConnectError("boom"), (200, completion(json.dumps(GOOD))))
    await rank(make_client(rec))
    assert len(rec.requests) == 2

    rec = Recorder(httpx.ReadTimeout("slow"), httpx.ReadTimeout("slow"))
    with pytest.raises(LLMUpstreamError, match="ReadTimeout"):
        await rank(make_client(rec))


@pytest.mark.parametrize("status", [400, 401, 403, 404])
async def test_client_errors_do_not_retry_and_hide_key(status):
    rec = Recorder((status, {"error": {"message": f"echo {KEY}"}}))
    with pytest.raises(LLMUpstreamError) as exc:
        await rank(make_client(rec))
    assert len(rec.requests) == 1
    assert KEY not in str(exc.value)
    assert f"{status}" in str(exc.value) or status == 404


async def test_response_format_400_hint():
    rec = Recorder((400, {"error": {"message": "response_format json_schema unsupported"}}))
    with pytest.raises(LLMUpstreamError, match="json_object"):
        await rank(make_client(rec))


async def test_missing_config_makes_no_network_call():
    rec = Recorder()
    client = OpenAICompatibleLLMClient(
        Settings(_env_file=None),
        httpx.AsyncClient(transport=httpx.MockTransport(rec)),
    )
    with pytest.raises(LLMConfigError):
        await rank(client)
    assert rec.requests == []

    no_key = make_client(rec, llm_api_key=None)
    with pytest.raises(LLMConfigError):
        await rank(no_key)


async def test_invalid_json_triggers_one_repair():
    rec = Recorder(
        (200, completion("not json at all")), (200, completion(json.dumps(GOOD)))
    )
    out = await rank(make_client(rec))
    assert out.rankings
    assert len(rec.requests) == 2
    repair = rec.bodies()[1]["messages"]
    assert repair[-2] == {"role": "assistant", "content": "not json at all"}
    assert repair[-1]["role"] == "user"
    assert "not usable" in repair[-1]["content"]


async def test_second_invalid_response_raises():
    rec = Recorder((200, completion("nope")), (200, completion("still nope")))
    with pytest.raises(LLMUpstreamError, match="twice"):
        await rank(make_client(rec))
    assert len(rec.requests) == 2  # exactly one repair, no loop


async def test_schema_violation_repaired():
    bad = {"summary": "s", "rankings": [{"id": 5, "explanation": "x"}]}
    rec = Recorder((200, completion(json.dumps(bad))), (200, completion(json.dumps(GOOD))))
    await rank(make_client(rec))
    assert "rankings.0.id" in rec.bodies()[1]["messages"][-1]["content"]


@pytest.mark.parametrize(
    "first",
    [
        {"choices": []},
        {"choices": [{"message": {"content": None}, "finish_reason": "stop"}]},
        completion(json.dumps(GOOD)[:20], finish_reason="length"),
    ],
)
async def test_empty_or_truncated_output_repaired(first):
    rec = Recorder((200, first), (200, completion(json.dumps(GOOD))))
    await rank(make_client(rec))
    assert len(rec.requests) == 2


async def test_content_filter_fails_immediately():
    rec = Recorder((200, completion("", finish_reason="content_filter")))
    with pytest.raises(LLMUpstreamError, match="declined"):
        await rank(make_client(rec))
    assert len(rec.requests) == 1


async def test_retry_budget_shared_with_repair():
    rec = Recorder(
        (500, {}), (200, completion("junk")), (429, {})
    )
    with pytest.raises(LLMUpstreamError, match="HTTP 429"):
        await rank(make_client(rec))
    assert len(rec.requests) == 3


async def test_overall_deadline():
    async def slow(request):
        await asyncio.sleep(1)
        return httpx.Response(200, json=completion(json.dumps(GOOD)))

    client = OpenAICompatibleLLMClient(
        settings(llm_overall_deadline_seconds=0.05),
        httpx.AsyncClient(transport=httpx.MockTransport(slow)),
    )
    with pytest.raises(LLMUpstreamError, match="allowed time"):
        await rank(client)


async def test_key_never_logged(caplog):
    caplog.set_level(logging.DEBUG)
    rec = Recorder((500, {"error": KEY}), (200, completion("junk " + KEY)), (200, completion("x")))
    with pytest.raises(LLMUpstreamError) as exc:
        await rank(make_client(rec))
    assert KEY not in caplog.text
    assert KEY not in str(exc.value)


def test_parse_variants():
    payload = json.dumps(GOOD)
    assert parse_llm_content(f"```json\n{payload}\n```").summary == "Two places."
    assert parse_llm_content(f"Sure! Here you go:\n{payload}\nHope it helps.").rankings
    assert parse_llm_content(f"<think>hmm {{not json}}</think>\n{payload}").rankings
    extra = json.dumps({**GOOD, "unknown": 1})
    assert parse_llm_content(extra).summary == "Two places."


async def test_usage_total_tokens_replaces_reservation():
    body = completion(json.dumps(GOOD))
    body["usage"] = {"total_tokens": 700}
    client = make_client(Recorder((200, body)))
    await rank(client)
    assert client.rate_limiter.snapshot()["tokens_last_minute"] == 700


async def test_every_http_attempt_counts_toward_quota():
    rec = Recorder((500, {}), (200, completion(json.dumps(GOOD))))
    client = make_client(rec)
    await rank(client)
    assert client.rate_limiter.snapshot()["requests_last_minute"] == 2


async def test_repair_call_is_also_rate_limited():
    rec = Recorder((200, completion("nope")), (200, completion(json.dumps(GOOD))))
    client = make_client(rec)
    await rank(client)
    assert client.rate_limiter.snapshot()["requests_last_minute"] == 2


async def test_local_quota_blocks_call_before_network():
    from app.recommend.ratelimit import LLMRateLimiter

    rec = Recorder((200, completion(json.dumps(GOOD))))
    limiter = LLMRateLimiter(rpm=1, max_wait_seconds=0)
    http = httpx.AsyncClient(transport=httpx.MockTransport(rec))
    client = OpenAICompatibleLLMClient(settings(), http, rate_limiter=limiter)
    await rank(client)
    with pytest.raises(LLMRateLimitError) as exc_info:
        await rank(client)
    assert exc_info.value.retry_after and exc_info.value.retry_after > 0
    assert len(rec.requests) == 1  # second call never reached the provider
    assert KEY not in str(exc_info.value)


async def test_oversized_request_is_rejected_locally():
    rec = Recorder((200, completion(json.dumps(GOOD))))
    huge = [{"role": "user", "content": "x" * 40_000}]  # ~13K tokens > 8K TPM
    with pytest.raises(LLMRateLimitError) as exc_info:
        await make_client(rec).rank(huge, RESPONSE_SCHEMA)
    assert exc_info.value.retry_after is None
    assert rec.requests == []


async def test_provider_429_blocks_following_calls():
    rec = Recorder((429, {}, {"retry-after": "120"}), (200, completion(json.dumps(GOOD))))
    client = make_client(rec, llm_rate_limit_max_wait_seconds=1)
    with pytest.raises(LLMRateLimitError):
        await rank(client)
    with pytest.raises(LLMRateLimitError):  # blocked locally, provider not contacted again
        await rank(client)
    assert len(rec.requests) == 1
