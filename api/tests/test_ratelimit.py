"""PostgresLimiter against a real Postgres (CI service container)."""

import uuid

import pytest
from app import db
from app.ratelimit import TABLE, PostgresLimiter
from evalplane_engine.l3.providers.base import ProviderError


@pytest.fixture()
def bucket():
    b = f"test|{uuid.uuid4().hex}"
    yield b
    db.execute(f"DELETE FROM {TABLE} WHERE bucket = %s", (b,))


def _count(bucket):
    return db.fetchone(f"SELECT count(*) AS n FROM {TABLE} WHERE bucket = %s", (bucket,))["n"]


def _limiter(bucket, sleeps, **kw):
    return PostgresLimiter(bucket, sleep=sleeps.append, **kw)


def test_grants_within_quota_without_waiting(bucket):
    sleeps: list[float] = []
    lim = _limiter(bucket, sleeps, rpm=3)
    for _ in range(3):
        lim.acquire(10)
    assert sleeps == []
    assert _count(bucket) == 3


def test_waits_when_rpm_exhausted(bucket):
    sleeps: list[float] = []
    lim = _limiter(bucket, sleeps, rpm=2)
    lim.acquire(1)
    lim.acquire(1)
    assert sleeps == []
    lim.acquire(1)
    assert len(sleeps) == 1
    assert 55 < sleeps[0] <= 60
    # FIFO: the next one queues behind the delayed slot
    lim.acquire(1)
    assert sleeps[1] > 55


def test_tpm_exhaustion_waits(bucket):
    sleeps: list[float] = []
    lim = _limiter(bucket, sleeps, tpm=100)
    lim.acquire(80)
    lim.acquire(30)
    assert len(sleeps) == 1 and sleeps[0] > 55


def test_raises_and_reserves_nothing_when_wait_exceeds_max(bucket):
    sleeps: list[float] = []
    lim = _limiter(bucket, sleeps, rpm=1, max_wait_s=5)
    lim.acquire(1)
    with pytest.raises(ProviderError, match="max wait"):
        lim.acquire(1)
    assert _count(bucket) == 1
    assert sleeps == []


def test_two_instances_share_quota(bucket):
    sleeps_a: list[float] = []
    sleeps_b: list[float] = []
    a = _limiter(bucket, sleeps_a, rpm=1)
    b = _limiter(bucket, sleeps_b, rpm=1)
    a.acquire(1)
    b.acquire(1)
    assert sleeps_a == []
    assert len(sleeps_b) == 1 and sleeps_b[0] > 55


def test_buckets_are_independent(bucket):
    sleeps: list[float] = []
    _limiter(bucket, sleeps, rpm=1).acquire(1)
    _limiter(bucket + "-other", sleeps, rpm=1).acquire(1)
    assert sleeps == []
    db.execute(f"DELETE FROM {TABLE} WHERE bucket = %s", (bucket + "-other",))


def test_old_rows_are_pruned(bucket):
    db.execute(
        f"INSERT INTO {TABLE} (bucket, reserved_at, tokens) "
        "VALUES (%s, now() - interval '5 minutes', 1)",
        (bucket,),
    )
    sleeps: list[float] = []
    _limiter(bucket, sleeps, rpm=5).acquire(1)
    assert _count(bucket) == 1


def test_no_limits_is_noop(bucket):
    sleeps: list[float] = []
    _limiter(bucket, sleeps).acquire(1000)
    assert _count(bucket) == 0 and sleeps == []


@pytest.mark.no_db
def test_compute_slot_pure():
    from app.ratelimit import compute_slot

    assert compute_slot([], 5, 1, None) == 0.0
    assert compute_slot([(0.0, 1)], 5, 1, None) == 60.0
    assert compute_slot([(-10.0, 50)], 60, None, 100) == 50.0


@pytest.mark.no_db
def test_build_azure_limiter_scope(monkeypatch):
    from app.ratelimit import FallbackLimiter, build_azure_limiter

    monkeypatch.setenv("AZURE_OPENAI_RPM", "10")
    monkeypatch.setenv("DATABASE_URL", "postgresql://x/y")
    monkeypatch.setenv("AZURE_OPENAI_RATELIMIT_SCOPE", "process")
    assert build_azure_limiter(30) is None
    monkeypatch.setenv("AZURE_OPENAI_RATELIMIT_SCOPE", "cluster")
    assert isinstance(build_azure_limiter(30), FallbackLimiter)
    monkeypatch.delenv("DATABASE_URL")
    assert build_azure_limiter(30) is None


def test_compute_slot_terminates_when_window_shift_rounds_down():
    from app.ratelimit import compute_slot

    x = -0.1  # (x + 60) - 60 < x in floats
    assert (x + 60) - 60 < x
    assert compute_slot([(x, 1), (-0.05, 1)], 1, 1, None) == pytest.approx(59.95)
    assert compute_slot([(x, 1)], 1, 1, None) == pytest.approx(59.9)
