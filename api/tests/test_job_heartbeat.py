"""Job lock heartbeat: a long-running job keeps its lock; a crashed worker's job is still reclaimed."""

import logging
import threading

import pytest
from app import db
from app.services import jobs


@pytest.mark.no_db
def test_heartbeat_refreshes_until_stopped():
    calls = []
    ticked = threading.Event()

    def refresh(job_id, worker):
        calls.append((job_id, worker))
        if len(calls) >= 3:
            ticked.set()
        return True

    hb = jobs.Heartbeat({"id": "j1"}, "w1", interval_s=0.01, refresh=refresh)
    with hb:
        assert ticked.wait(5), "heartbeat never refreshed the lock"
        assert hb.is_alive()
    assert not hb.is_alive()
    n = len(calls)
    assert n >= 3 and all(c == ("j1", "w1") for c in calls)
    threading.Event().wait(0.05)
    assert len(calls) == n, "heartbeat kept running after stop"


@pytest.mark.no_db
def test_heartbeat_stops_when_body_raises():
    hb = jobs.Heartbeat({"id": "j1"}, "w1", interval_s=0.01, refresh=lambda *_: True)
    with pytest.raises(RuntimeError, match="boom"), hb:
        raise RuntimeError("boom")
    assert not hb.is_alive()


@pytest.mark.no_db
def test_heartbeat_warns_and_stops_when_lock_lost(caplog):
    done = threading.Event()

    def refresh(job_id, worker):
        done.set()
        return False

    hb = jobs.Heartbeat({"id": "j1"}, "w1", interval_s=0.01, refresh=refresh)
    with caplog.at_level(logging.WARNING, logger="evalplane.jobs"), hb:
        assert done.wait(5)
        hb.join_thread(5)
    assert hb.lost
    assert any("no longer locked" in r.getMessage() for r in caplog.records)


@pytest.mark.no_db
def test_heartbeat_survives_refresh_errors():
    calls = []

    def refresh(job_id, worker):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("db blip")
        return True

    hb = jobs.Heartbeat({"id": "j1"}, "w1", interval_s=0.01, refresh=refresh)
    with hb:
        for _ in range(500):
            if len(calls) >= 3:
                break
            threading.Event().wait(0.01)
    assert len(calls) >= 3


@pytest.mark.no_db
def test_heartbeat_interval_is_well_under_lock_timeout(monkeypatch):
    monkeypatch.delenv("EVALPLANE_JOB_HEARTBEAT_S", raising=False)
    assert 0 < jobs.heartbeat_interval() <= jobs.LOCK_TIMEOUT_S / 5
    monkeypatch.setenv("EVALPLANE_JOB_HEARTBEAT_S", "7")
    assert jobs.heartbeat_interval() == 7
    monkeypatch.setenv("EVALPLANE_JOB_HEARTBEAT_S", "garbage")
    assert jobs.heartbeat_interval() == jobs.HEARTBEAT_S


def _enqueue(kind="test.heartbeat"):
    with db.tx() as conn:
        return jobs.enqueue(conn, kind, {})


def _lock_age_s(job_id):
    return db.fetchone(
        "SELECT extract(epoch FROM now() - locked_at) AS age FROM jobs WHERE id=%s", (job_id,)
    )["age"]


def test_refresh_lock_updates_locked_at_only_for_owner():
    _enqueue()
    job = jobs.claim("w-owner")
    assert job and job["locked_by"] == "w-owner"
    db.execute(
        "UPDATE jobs SET locked_at = now() - interval '10 minutes' WHERE id=%s", (job["id"],)
    )
    assert _lock_age_s(job["id"]) > 500
    assert jobs.refresh_lock(job["id"], "someone-else") is False
    assert _lock_age_s(job["id"]) > 500
    assert jobs.refresh_lock(job["id"], "w-owner") is True
    assert _lock_age_s(job["id"]) < 30
    jobs.finish(job)
    assert jobs.refresh_lock(job["id"], "w-owner") is False  # finished jobs are not refreshed


def test_long_running_job_is_not_reclaimed_but_crashed_one_is(monkeypatch):
    """With a heartbeat the lock stays fresh past the timeout; without one it is re-queued."""
    monkeypatch.setattr(jobs, "LOCK_TIMEOUT_S", 1)
    jobs.process_all()  # the jobs table is shared: drain other tests' jobs first
    jid = _enqueue()
    job = jobs.claim("w1")
    assert str(job["id"]) == str(jid)

    def owner():
        return db.fetchone("SELECT status, locked_by FROM jobs WHERE id=%s", (jid,))

    with jobs.Heartbeat(job, "w1", interval_s=0.1):
        threading.Event().wait(2.5)
        other = jobs.claim("w2")  # may pick up an unrelated job; it must not be ours
        assert other is None or str(other["id"]) != str(jid)
        if other:
            jobs.finish(other)
        assert owner() == {"status": "running", "locked_by": "w1"}
    # heartbeat gone (worker crashed): the lock ages out and the job is reclaimed
    threading.Event().wait(1.5)
    again = jobs.claim("w2")
    while again and str(again["id"]) != str(jid):
        jobs.finish(again)
        again = jobs.claim("w2")
    assert again and again["locked_by"] == "w2"
    jobs.finish(again)


def test_process_one_heartbeats_while_handler_runs(monkeypatch):
    seen = []

    def slow(job):
        db.execute(
            "UPDATE jobs SET locked_at = now() - interval '10 minutes' WHERE id=%s", (job["id"],)
        )
        threading.Event().wait(0.5)
        seen.append(_lock_age_s(job["id"]))

    monkeypatch.setitem(jobs.HANDLERS, "test.slow", slow)
    monkeypatch.setattr(jobs, "HEARTBEAT_S", 0.1)
    monkeypatch.delenv("EVALPLANE_JOB_HEARTBEAT_S", raising=False)
    jobs.process_all()  # drain jobs queued by other tests so process_one picks ours
    jid = _enqueue("test.slow")
    assert jobs.process_one("w-slow") is True
    assert seen and seen[0] < 5, "handler ran 0.5s with a 10-minute-old lock and no refresh"
    assert db.fetchone("SELECT status FROM jobs WHERE id=%s", (jid,))["status"] == "succeeded"


def test_migration_003_dedupes_then_enforces_uniqueness(proj):
    """Re-applying the (idempotent) migration on a table that holds duplicates keeps the earliest."""
    import uuid

    from app import migrate

    from tests.conftest import make_dataset, make_evaluator

    ds, _ = make_dataset(proj, [{"external_id": "a", "input": "1"}])
    ev = make_evaluator(proj, "em", "l1.exact_match", {})
    run = proj.post(
        "/v1/runs",
        {
            "dataset_id": ds["id"],
            "evaluator_ids": [ev["id"]],
            "observations": [{"item_id": "a", "observation": {"output": "1"}}],
        },
    ).json()
    jobs.process_all()
    idx = "eval_results_run_item_epoch_evaluator_uniq"
    db.execute(f"DROP INDEX {idx}")
    first = db.fetchone("SELECT * FROM eval_results WHERE run_id=%s", (run["id"],))
    for i in range(2):
        db.execute(
            "INSERT INTO eval_results (id, project_id, run_id, item_id, epoch, evaluator_id, label, "
            "created_at) VALUES (%s,%s,%s,%s,%s,%s,'fail', now() + make_interval(secs => %s))",
            (
                uuid.uuid4(),
                first["project_id"],
                first["run_id"],
                first["item_id"],
                first["epoch"],
                first["evaluator_id"],
                i + 1,
            ),
        )
    assert (
        db.fetchone("SELECT count(*) n FROM eval_results WHERE run_id=%s", (run["id"],))["n"] == 3
    )
    sql = (migrate.migrations_dir() / "003_result_idempotency.sql").read_text(encoding="utf-8")
    db.execute(sql)
    rows = db.fetchall("SELECT id, label FROM eval_results WHERE run_id=%s", (run["id"],))
    assert [r["id"] for r in rows] == [first["id"]] and rows[0]["label"] == first["label"]
    assert db.fetchone("SELECT 1 AS ok FROM pg_indexes WHERE indexname=%s", (idx,))
