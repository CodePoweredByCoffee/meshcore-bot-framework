from meshcore_bot.limits import ChunkBudget, RateLimiter


def test_cooldown():
    limiter = RateLimiter(cooldown_seconds=30)
    assert limiter.check("a", 100)[0]
    limiter.record("a", 100)
    allowed, reason = limiter.check("a", 110)
    assert not allowed
    assert "cooldown" in reason
    assert limiter.check("a", 131)[0]


def test_hourly_quota_and_rollover():
    limiter = RateLimiter(per_hour=2)
    for ts in (100, 200):
        assert limiter.check("a", ts)[0]
        limiter.record("a", ts)
    assert not limiter.check("a", 300)[0]
    assert limiter.check("a", 3701)[0]


def test_keys_are_independent():
    limiter = RateLimiter(cooldown_seconds=30)
    limiter.record("a", 100)
    assert limiter.check("b", 100)[0]


def test_chunk_budget_rolls():
    budget = ChunkBudget(per_hour=3)
    assert budget.can_send(2, 100)
    budget.record(2, 100)
    assert not budget.can_send(2, 110)
    assert budget.can_send(1, 110)
    assert budget.can_send(3, 3701)


def test_zero_budget_means_unlimited():
    budget = ChunkBudget(per_hour=0)
    assert budget.can_send(999, 0)
