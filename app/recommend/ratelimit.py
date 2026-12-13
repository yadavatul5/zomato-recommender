"""Client-side quota guard for the LLM provider.

Groq free-tier limits for ``openai/gpt-oss-120b`` are 30 requests/minute, 1,000
requests/day, 8,000 tokens/minute and 200,000 tokens/day. The limiter keeps rolling
windows of every call we make and makes a new call wait (briefly) or fail fast *before*
it would breach a limit, so the provider never has to answer with HTTP 429.

Token accounting: before a call we reserve ``estimated prompt tokens + max_tokens``
(the provider charges the requested completion budget up front); once the response
arrives the reservation is replaced with the real ``usage.total_tokens``.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.config import Settings

MINUTE_SECONDS = 60.0
DAY_SECONDS = 86_400.0
# Deliberately pessimistic (English text is ~4 chars/token; JSON, names and "₹" cost more).
CHARS_PER_TOKEN = 3.0
PER_MESSAGE_OVERHEAD_TOKENS = 4
_WAKE_PAD_SECONDS = 0.05


class RateLimitExceeded(Exception):
    """A call cannot be admitted within the allowed wait.

    ``retry_after`` is the number of seconds until it could be, or ``None`` when the
    request can never fit (it is larger than a whole per-minute window).
    """

    def __init__(self, message: str, retry_after: float | None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def estimate_tokens(messages: Sequence[dict[str, str]]) -> int:
    """Cheap, conservative token estimate for a chat prompt."""
    chars = sum(len(m.get("content", "")) for m in messages)
    return math.ceil(chars / CHARS_PER_TOKEN) + PER_MESSAGE_OVERHEAD_TOKENS * len(messages)


@dataclass
class _Entry:
    ts: float
    tokens: int


class Reservation:
    """Handle returned by :meth:`LLMRateLimiter.acquire` to settle real usage later."""

    def __init__(self, entry: _Entry) -> None:
        self._entry = entry


class LLMRateLimiter:
    def __init__(
        self,
        *,
        rpm: int = 0,
        rpd: int = 0,
        tpm: int = 0,
        tpd: int = 0,
        max_wait_seconds: float = 15.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """Limits of ``0`` are disabled."""
        self._windows = (
            ("minute", MINUTE_SECONDS, rpm, tpm),
            ("day", DAY_SECONDS, rpd, tpd),
        )
        self._max_wait = max_wait_seconds
        self._clock = clock
        self._sleep = sleep
        self._entries: deque[_Entry] = deque()
        self._blocked_until = 0.0
        self._lock = asyncio.Lock()

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> LLMRateLimiter:
        return cls(
            rpm=settings.llm_rpm_limit,
            rpd=settings.llm_rpd_limit,
            tpm=settings.llm_tpm_limit,
            tpd=settings.llm_tpd_limit,
            max_wait_seconds=settings.llm_rate_limit_max_wait_seconds,
            sleep=sleep,
        )

    # ------------------------------------------------------------------ #

    async def acquire(self, tokens: int) -> Reservation:
        """Reserve one request worth ``tokens``; waits up to ``max_wait_seconds`` in total."""
        waited = 0.0
        while True:
            async with self._lock:
                now = self._clock()
                wait = self._required_wait(now, tokens)
                if wait <= 0:
                    entry = _Entry(now, tokens)
                    self._entries.append(entry)
                    return Reservation(entry)
            if waited + wait > self._max_wait:
                raise RateLimitExceeded(
                    "LLM quota is exhausted for now.", retry_after=math.ceil(wait)
                )
            await self._sleep(wait + _WAKE_PAD_SECONDS)
            waited += wait + _WAKE_PAD_SECONDS

    def record_usage(self, reservation: Reservation, actual_tokens: int) -> None:
        """Replace the up-front estimate with the provider-reported token count."""
        reservation._entry.tokens = max(0, actual_tokens)

    def penalize(self, seconds: float) -> None:
        """Block all calls for ``seconds`` (the provider told us to back off)."""
        self._blocked_until = max(self._blocked_until, self._clock() + max(0.0, seconds))

    def snapshot(self) -> dict[str, int]:
        """Current rolling usage, for logs and diagnostics."""
        now = self._clock()
        self._prune(now)
        minute = [e for e in self._entries if e.ts > now - MINUTE_SECONDS]
        return {
            "requests_last_minute": len(minute),
            "tokens_last_minute": sum(e.tokens for e in minute),
            "requests_last_day": len(self._entries),
            "tokens_last_day": sum(e.tokens for e in self._entries),
        }

    # ------------------------------------------------------------------ #

    def _prune(self, now: float) -> None:
        while self._entries and self._entries[0].ts <= now - DAY_SECONDS:
            self._entries.popleft()

    def _required_wait(self, now: float, tokens: int) -> float:
        """Seconds until a call of ``tokens`` fits every window (0 = admit now)."""
        self._prune(now)
        wait = max(0.0, self._blocked_until - now)
        for name, window, req_limit, tok_limit in self._windows:
            if tok_limit and tokens > tok_limit:
                raise RateLimitExceeded(
                    f"A single request (~{tokens} tokens) exceeds the {name} token limit "
                    f"({tok_limit}).",
                    retry_after=None,
                )
            entries = [e for e in self._entries if e.ts > now - window]
            if req_limit and len(entries) >= req_limit:
                # The call fits once enough of the oldest entries have aged out.
                expiring = entries[len(entries) - req_limit]
                wait = max(wait, expiring.ts + window - now)
            if tok_limit:
                used = sum(e.tokens for e in entries)
                for e in entries:
                    if used + tokens <= tok_limit:
                        break
                    used -= e.tokens
                    wait = max(wait, e.ts + window - now)
        return wait
