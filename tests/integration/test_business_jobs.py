from pathlib import Path
from uuid import uuid4

import pytest

from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.business import experiment as e
from concuragent.domains.concurrency.business.contract import Business, plan, qualify
from concuragent.domains.concurrency.business.oracle import Observation, State
from concuragent.workspace.copy import materialize


@pytest.fixture
def task(monkeypatch, tmp_path: Path):
    job = tmp_path / "jobs" / uuid4().hex
    job.mkdir(parents=True)
    work = tmp_path / "work"
    xml = work / e.source.XML
    xml.parent.mkdir(parents=True)
    xml.write_text('<mapper><update id="updateAddLockCount">update t</update></mapper>')
    spec = Business(image="build", runtime="run", driver_hash="1")
    monkeypatch.setattr(e, "plan", lambda _: spec)
    monkeypatch.setattr(e.lab, "check", lambda: None)
    monkeypatch.setattr(e.fixtures, "fixture", lambda _: None)
    monkeypatch.setattr(e.maven, "overlay", lambda _: None)
    monkeypatch.setattr(
        e.maven,
        "index",
        lambda *_: [
            e.maven.Anchor(mark=k, path=p, line=1, mapped_line=2, source_hash="hash", calls=())
            for k, p in [("entry", e.source.ENTRY), ("lock", e.source.LOCK)]
        ],
    )
    monkeypatch.setattr(e.maven, "instrument", lambda *_: None)
    monkeypatch.setattr(
        e.maven, "build", lambda i, r, s, *_: e.maven.Bundle(key=s.name, sha=s.name)
    )
    calls = []

    def drive(w, stage, run, attempt, image, b, mode, phase, dirty):
        calls.append(mode)
        phase("E10")
        serial = mode == "serial"
        return Observation(
            mode=mode,
            responses=["200 0000"] * (2 if serial else 16),
            marks=[] if serial else [f"CA_MARK entry {i}" for i in range(16)] + ["CA_MARK lock 2"],
            elapsed_ms=5,
            actual=State(orders=1, teams=1, locks=1 if serial else 3),
            replica="lag",
            background_verified=True,
            stock="0",
            reservation="leader",
        )

    monkeypatch.setattr(e.trial, "drive", drive)
    monkeypatch.setattr(e.trial, "cleanup", lambda *_: None)

    def run(cancel=False, sha=spec.fingerprint):
        return e.experiment(work, job, spec, materialize(work), sha, lambda _: None, lambda: cancel)

    return run, job, calls


def test_recomputable_and_once_only(task):
    run, job, calls = task
    first = run()
    assert first.outcome == "violated" and first.nodes[-1] == "E14"
    assert run().trials == first.trials and calls == ["serial", "parallel"]
    for update in (
        {"outcome": "passed"},
        {"cleanup": False},
        {"trials": list(reversed(first.trials))},
        {"probes": []},
        {"contract_hash": "changed"},
    ):
        with pytest.raises(RunError):
            qualify(first.model_copy(update=update))
    (job / "serial.json").unlink()
    assert run().outcome == "unknown" and calls == ["serial", "parallel"]


def test_cancel_before_start_and_control_failure(task, monkeypatch):
    run, job, calls = task
    assert run(True).outcome == "cancelled"
    assert run(sha="changed").reason == "contract_changed"
    assert not calls
    original = e.trial.drive

    def broken(*args):
        return original(*args).model_copy(update={"responses": ["200 E0104"] * 2})

    monkeypatch.setattr(e.trial, "drive", broken)
    assert run().reason == "failed_control"
    assert calls == ["serial"]


def test_cleanup_failure_never_passes(task, monkeypatch):
    def fail(*_):
        raise RuntimeError("private")

    run, _, calls = task
    monkeypatch.setattr(e.trial, "cleanup", fail)
    outcome = run()
    assert not outcome.cleanup and outcome.reason == "cleanup_failed"
    assert calls == ["serial"]


def test_recovery_cleans_before_cancel_or_changed_inputs(task, monkeypatch):
    run, job, calls = task

    def crash(*_):
        raise SystemExit

    monkeypatch.setattr(e.trial, "cleanup", crash)
    with pytest.raises(SystemExit):
        run()
    assert (job / "serial.json").exists() and not (job / "serial.done").exists()
    released = []
    monkeypatch.setattr(e.trial, "cleanup", lambda *args: released.append(args))
    assert run(cancel=True).outcome == "cancelled"
    owner = (job / "serial.started").read_text()
    assert released == [(job.parent.parent.name, job, owner)]
    assert (job / "serial.done").read_text() == owner
    assert run().outcome == "violated"
    assert calls == ["serial", "parallel"]


def test_receipt_without_attempt_is_never_replayed(task):
    run, job, calls = task
    run()
    (job / "serial.started").unlink()
    assert run().outcome == "unknown"
    assert calls == ["serial", "parallel"]


def test_never_reap_a_foreign_container_from_a_misplaced_marker(task, monkeypatch):
    run, job, calls = task
    (job / "serial.started").write_text(uuid4().hex)
    monkeypatch.setattr(e.trial, "cleanup", lambda *_: pytest.fail("foreign owner"))
    result = run()
    assert not result.cleanup and result.reason == "cleanup_failed" and not calls


def test_index_has_interruptible_checks_and_reaps_outside_checkpoint(task, monkeypatch):
    run, job, calls = task
    reaped = []

    def interrupted(*_):
        assert e.checkpoint.get()
        raise RunError("deadline")

    def reap(path, owner):
        assert not e.checkpoint.get()
        reaped.append((path, owner))

    monkeypatch.setattr(e.maven, "index", interrupted)
    monkeypatch.setattr(e.maven, "reap", reap)
    assert run().outcome == "timeout" and calls == ["serial"]
    assert reaped == [(job, job.name)] and not (job / "catalog.pending").exists()


def test_live_worker_cannot_be_declared_finished_by_another(task):
    run, job, calls = task
    with e.writer(job), pytest.raises(RunError, match="run_busy"):
        run()
    assert not calls


def test_freeze_plan(monkeypatch):
    from types import SimpleNamespace

    from concuragent.domains.concurrency.business import contract

    monkeypatch.setattr(contract, "profile", lambda _, image="base": SimpleNamespace(image=image))
    assert plan("original").fingerprint != plan("injected").fingerprint
