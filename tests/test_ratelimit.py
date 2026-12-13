import pytest

from app.config import Settings
from app.recommend.ratelimit import (
    DAY_SECONDS,
    LLMRateLimiter,
    RateLimitExceeded,
    estimate_tokens,
)


class FakeTime:
    """Deterministic clock whose ``sleep`` advances time."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps: list[float] = []

    def clock(self):
        return self.now

    async def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def make(ft, **kw):
    return LLMRateLimiter(clock=ft.clock, sleep=ft.sleep, **kw)


def test_estimate_tokens_is_conservative():
    msgs = [{"role": "system", "content": "x" * 300}, {"role": "user", "content": "y" * 30}]
    assert estimate_tokens(msgs) == 100 + 10 + 8


async def test_within_limits_admits_immediately():
    ft = FakeTime()
    limiter = make(ft, rpm=30, rpd=1000, tpm=8000, tpd=200_000)
    for _ in range(3):
        await limiter.acquire(1000)
    assert ft.sleeps == []
    assert limiter.snapshot()["requests_last_minute"] == 3


async def test_rpm_limit_waits_for_oldest_to_age_out():
    ft = FakeTime()
    limiter = make(ft, rpm=2, max_wait_seconds=60)
    await limiter.acquire(1)
    ft.now += 10
    await limiter.acquire(1)
    await limiter.acquire(1)  # third call must wait until the first is 60s old
    assert sum(ft.sleeps) == pytest.approx(50, abs=0.2)
    assert limiter.snapshot()["requests_last_minute"] == 2


async def test_tpm_limit_waits_and_never_exceeds_budget():
    ft = FakeTime()
    limiter = make(ft, tpm=8000, max_wait_seconds=60)
    await limiter.acquire(5000)
    ft.now += 20
    await limiter.acquire(2500)  # 7500 used, fits
    assert ft.sleeps == []
    await limiter.acquire(3000)  # needs the 5000 call to expire (40s away)
    assert sum(ft.sleeps) == pytest.approx(40, abs=0.2)
    assert limiter.snapshot()["tokens_last_minute"] <= 8000


async def test_actual_usage_replaces_reservation():
    ft = FakeTime()
    limiter = make(ft, tpm=8000)
    reservation = await limiter.acquire(6000)
    limiter.record_usage(reservation, 2000)
    await limiter.acquire(6000)  # fits only because the first call really used 2000
    assert ft.sleeps == []
    assert limiter.snapshot()["tokens_last_minute"] == 8000


async def test_fail_fast_when_wait_exceeds_max_wait():
    ft = FakeTime()
    limiter = make(ft, tpm=8000, max_wait_seconds=5)
    await limiter.acquire(7000)
    with pytest.raises(RateLimitExceeded) as exc_info:
        await limiter.acquire(2000)
    assert exc_info.value.retry_after == 60
    assert ft.sleeps == []  # did not block for a hopeless wait


async def test_daily_request_limit_fails_fast_with_retry_after():
    ft = FakeTime()
    limiter = make(ft, rpd=3, max_wait_seconds=15)
    for _ in range(3):
        await limiter.acquire(1)
        ft.now += 120  # spread out so the per-minute window never matters
    with pytest.raises(RateLimitExceeded) as exc_info:
        await limiter.acquire(1)
    assert exc_info.value.retry_after == pytest.approx(DAY_SECONDS - 360, abs=2)


async def test_daily_token_limit():
    ft = FakeTime()
    limiter = make(ft, tpd=200_000, max_wait_seconds=15)
    for _ in range(4):
        await limiter.acquire(50_000)
        ft.now += 90
    with pytest.raises(RateLimitExceeded):
        await limiter.acquire(1000)
    ft.now += DAY_SECONDS  # a day later everything has aged out
    await limiter.acquire(1000)


async def test_request_larger_than_window_can_never_fit():
    ft = FakeTime()
    limiter = make(ft, tpm=8000)
    with pytest.raises(RateLimitExceeded) as exc_info:
        await limiter.acquire(8001)
    assert exc_info.value.retry_after is None


async def test_zero_disables_limits():
    ft = FakeTime()
    limiter = make(ft)
    for _ in range(100):
        await limiter.acquire(10_000_000)
    assert ft.sleeps == []


async def test_penalize_blocks_new_calls():
    ft = FakeTime()
    limiter = make(ft, max_wait_seconds=10)
    limiter.penalize(4)
    await limiter.acquire(1)
    assert sum(ft.sleeps) == pytest.approx(4, abs=0.2)
    limiter.penalize(30)
    with pytest.raises(RateLimitExceeded):
        await limiter.acquire(1)


async def test_concurrent_callers_never_overshoot_rpm():
    import asyncio

    ft = FakeTime()
    limiter = make(ft, rpm=5, max_wait_seconds=600)
    await asyncio.gather(*(limiter.acquire(1) for _ in range(12)))
    # No 60s window ever contained more than 5 calls.
    stamps = sorted(e.ts for e in limiter._entries)
    for i, ts in enumerate(stamps):
        assert len([t for t in stamps[i:] if t < ts + 60]) <= 5


def test_from_settings_uses_groq_gpt_oss_limits():
    limiter = LLMRateLimiter.from_settings(Settings(_env_file=None))
    assert [(w[0], w[2], w[3]) for w in limiter._windows] == [
        ("minute", 30, 8000),
        ("day", 1000, 200_000),
    ]
