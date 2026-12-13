"""OpenAI-compatible chat client (Groq: openai/gpt-oss-120b).

Error messages and logs never contain the API key or provider response bodies.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlparse

import httpx
from pydantic import ValidationError

from app.config import Settings
from app.recommend.prompt import LLMRecommendationOutput
from app.recommend.ratelimit import (
    LLMRateLimiter,
    RateLimitExceeded,
    Reservation,
    estimate_tokens,
)

logger = logging.getLogger(__name__)

RETRY_AFTER_CAP_SECONDS = 3.0
DEFAULT_RETRY_DELAY_SECONDS = 0.5
CHAT_PATH = "/chat/completions"
SCHEMA_NAME = "restaurant_recommendations"
_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_MAX_ERROR_CHARS = 500


class LLMError(RuntimeError):
    """Base class for LLM failures."""


class LLMConfigError(LLMError):
    """LLM settings are missing or invalid."""


class LLMUpstreamError(LLMError):
    """The provider failed, timed out, or returned unusable output twice."""


class LLMRateLimitError(LLMUpstreamError):
    """Provider quota (ours or theirs) is used up; ``retry_after`` seconds until it frees."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class _InvalidOutput(Exception):
    """Model output that cannot be parsed or validated (eligible for one repair)."""


class LLMClient(Protocol):
    async def rank(
        self, messages: Sequence[dict[str, str]], response_schema: dict[str, Any]
    ) -> LLMRecommendationOutput: ...


@dataclass
class _Completion:
    content: str | None
    finish_reason: str | None
    has_choices: bool


@dataclass
class _CallState:
    retried: bool = False


def chat_completions_url(base_url: str) -> str:
    """Normalize so the request hits exactly one ``.../chat/completions`` URL."""
    base = base_url.strip().rstrip("/")
    parsed = urlparse(base)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise LLMConfigError("LLM_BASE_URL must be a valid http(s) URL.")
    if base.endswith(CHAT_PATH):
        return base
    return base + CHAT_PATH


def _validation_summary(exc: ValidationError) -> str:
    parts = [f"{'.'.join(str(p) for p in e['loc']) or 'root'}: {e['msg']}" for e in exc.errors()]
    return "; ".join(parts)[:_MAX_ERROR_CHARS]


def parse_llm_content(text: str | None) -> LLMRecommendationOutput:
    """Extract and validate the JSON object from model text.

    Tolerates ``<think>`` blocks, markdown fences, and prose around the object.
    """
    if text is None or not text.strip():
        raise _InvalidOutput("The reply was empty.")
    cleaned = _THINK_RE.sub("", text)
    decoder = json.JSONDecoder()
    last_error = "No JSON object found in the reply."
    position = cleaned.find("{")
    while position != -1:
        try:
            obj, _ = decoder.raw_decode(cleaned, position)
        except json.JSONDecodeError as exc:
            last_error = f"Invalid JSON: {exc.msg} (char {exc.pos})."
            position = cleaned.find("{", position + 1)
            continue
        # The first complete object wins; validate it and stop.
        try:
            return LLMRecommendationOutput.model_validate(obj)
        except ValidationError as exc:
            raise _InvalidOutput(
                f"JSON did not match the required schema: {_validation_summary(exc)}"
            ) from None
    raise _InvalidOutput(last_error)


class OpenAICompatibleLLMClient:
    def __init__(
        self,
        settings: Settings,
        http_client: httpx.AsyncClient | None = None,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rate_limiter: LLMRateLimiter | None = None,
    ) -> None:
        self._settings = settings
        self._client = http_client
        self._owns_client = http_client is None
        self._sleep = sleep
        # One limiter per client, shared by every call (initial, retry, and repair).
        self.rate_limiter = rate_limiter or LLMRateLimiter.from_settings(settings, sleep=sleep)

    async def aclose(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    # ------------------------------------------------------------------ #

    def _require_config(self) -> str:
        s = self._settings
        if not s.llm_configured:
            raise LLMConfigError(
                "LLM_BASE_URL, LLM_API_KEY, and LLM_MODEL must all be set to get recommendations."
            )
        assert s.llm_base_url is not None
        return chat_completions_url(s.llm_base_url)

    def _payload(
        self, messages: Sequence[dict[str, str]], response_schema: dict[str, Any]
    ) -> dict[str, Any]:
        s = self._settings
        payload: dict[str, Any] = {
            "model": s.llm_model,
            "messages": list(messages),
            "temperature": 0.2,
            "max_tokens": s.llm_max_tokens,
        }
        if s.llm_reasoning_effort:
            payload["reasoning_effort"] = s.llm_reasoning_effort
        if s.llm_response_format == "json_schema":
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": SCHEMA_NAME, "strict": True, "schema": response_schema},
            }
        elif s.llm_response_format == "json_object":
            payload["response_format"] = {"type": "json_object"}
        return payload

    async def rank(
        self, messages: Sequence[dict[str, str]], response_schema: dict[str, Any]
    ) -> LLMRecommendationOutput:
        url = self._require_config()
        try:
            async with asyncio.timeout(self._settings.llm_overall_deadline_seconds):
                return await self._rank(url, messages, response_schema)
        except TimeoutError as exc:
            raise LLMUpstreamError("The model did not answer within the allowed time.") from exc

    async def _rank(
        self, url: str, messages: Sequence[dict[str, str]], response_schema: dict[str, Any]
    ) -> LLMRecommendationOutput:
        state = _CallState()
        first = await self._complete(url, self._payload(messages, response_schema), state)
        try:
            return self._parse(first)
        except _InvalidOutput as invalid:
            logger.warning("LLM output invalid, requesting one repair: %s", invalid)
            repair_messages = list(messages)
            if first.content:
                repair_messages.append({"role": "assistant", "content": first.content})
            repair_messages.append(
                {
                    "role": "user",
                    "content": (
                        f"Your previous reply was not usable: {invalid}\n"
                        "Reply again with ONLY the JSON object in the required shape."
                    ),
                }
            )
        second = await self._complete(url, self._payload(repair_messages, response_schema), state)
        try:
            return self._parse(second)
        except _InvalidOutput as invalid:
            raise LLMUpstreamError(f"The model returned unusable output twice: {invalid}") from None

    @staticmethod
    def _parse(completion: _Completion) -> LLMRecommendationOutput:
        if not completion.has_choices:
            raise _InvalidOutput("The reply contained no choices.")
        if completion.finish_reason == "length":
            raise _InvalidOutput("The reply was cut off (finish_reason=length).")
        return parse_llm_content(completion.content)

    # ------------------------------------------------------------------ #

    async def _complete(self, url: str, payload: dict[str, Any], state: _CallState) -> _Completion:
        data = await self._post(url, payload, state)
        choices = data.get("choices") if isinstance(data, dict) else None
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            return _Completion(None, None, has_choices=False)
        choice = choices[0]
        message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
        finish_reason = choice.get("finish_reason")
        if finish_reason == "content_filter" or message.get("refusal"):
            raise LLMUpstreamError("The model declined to answer.")
        content = message.get("content")
        return _Completion(
            content if isinstance(content, str) else None, finish_reason, has_choices=True
        )

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient()
        return self._client

    async def _post(self, url: str, payload: dict[str, Any], state: _CallState) -> Any:
        api_key = self._settings.llm_api_key
        assert api_key is not None
        headers = {"Authorization": f"Bearer {api_key.get_secret_value()}"}
        # Reserve quota for prompt + requested completion; every HTTP attempt counts.
        reserve = estimate_tokens(payload["messages"]) + int(payload["max_tokens"])
        while True:
            reservation = await self._reserve(reserve)
            try:
                response = await self._http().post(
                    url,
                    json=payload,
                    headers=headers,
                    timeout=self._settings.llm_timeout_seconds,
                )
            except httpx.HTTPError as exc:
                if state.retried:
                    raise LLMUpstreamError(
                        f"Could not reach the model provider ({type(exc).__name__})."
                    ) from None
                state.retried = True
                logger.warning("LLM request failed (%s); retrying once", type(exc).__name__)
                await self._sleep(DEFAULT_RETRY_DELAY_SECONDS)
                continue

            status = response.status_code
            if 200 <= status < 300:
                try:
                    data = response.json()
                except ValueError:
                    raise LLMUpstreamError("The model provider sent a non-JSON response.") from None
                self._settle_usage(reservation, data)
                return data

            if status == 429:
                # The provider says we are over quota: back off for everyone, and do not
                # burn another request on a wait we cannot afford.
                provider_delay = self._provider_retry_after(response)
                if state.retried or provider_delay > RETRY_AFTER_CAP_SECONDS:
                    self.rate_limiter.penalize(provider_delay)
                    raise LLMRateLimitError(
                        "The model provider rate limit was hit (HTTP 429).",
                        retry_after=math.ceil(provider_delay),
                    )
                state.retried = True
                logger.warning("LLM provider returned HTTP 429; retrying once")
                await self._sleep(provider_delay)
                continue

            if status >= 500:
                if state.retried:
                    raise LLMUpstreamError(f"The model provider failed (HTTP {status}).")
                state.retried = True
                logger.warning("LLM provider returned HTTP %d; retrying once", status)
                await self._sleep(DEFAULT_RETRY_DELAY_SECONDS)
                continue

            raise LLMUpstreamError(self._client_error_message(status, response))

    async def _reserve(self, tokens: int) -> Reservation:
        try:
            return await self.rate_limiter.acquire(tokens)
        except RateLimitExceeded as exc:
            logger.warning(
                "LLM call blocked by local quota guard retry_after=%s usage=%s",
                exc.retry_after,
                self.rate_limiter.snapshot(),
            )
            raise LLMRateLimitError(
                "Local LLM quota (requests/tokens per minute or day) is used up.",
                retry_after=exc.retry_after,
            ) from None

    def _settle_usage(self, reservation: Reservation, data: Any) -> None:
        """Swap the up-front estimate for the provider-reported token count."""
        usage = data.get("usage") if isinstance(data, dict) else None
        total = usage.get("total_tokens") if isinstance(usage, dict) else None
        if isinstance(total, int) and not isinstance(total, bool):
            self.rate_limiter.record_usage(reservation, total)
        logger.info("LLM usage after call: %s", self.rate_limiter.snapshot())

    @staticmethod
    def _provider_retry_after(response: httpx.Response) -> float:
        """Seconds the provider asked us to wait (uncapped; default when absent/garbled)."""
        raw = response.headers.get("retry-after")
        try:
            delay = float(raw) if raw is not None else DEFAULT_RETRY_DELAY_SECONDS
        except ValueError:
            delay = DEFAULT_RETRY_DELAY_SECONDS
        return max(delay, 0.0)

    @staticmethod
    def _client_error_message(status: int, response: httpx.Response) -> str:
        if status in (401, 403):
            return f"The provider rejected the credentials (HTTP {status}); check LLM_API_KEY."
        if status == 404:
            return "The model provider returned HTTP 404. Check LLM_BASE_URL and LLM_MODEL."
        message = f"The model provider rejected the request (HTTP {status})."
        if status == 400:
            body = response.text.lower()
            if "response_format" in body or "json_schema" in body:
                message += " The model may not support this LLM_RESPONSE_FORMAT; try json_object."
        return message
