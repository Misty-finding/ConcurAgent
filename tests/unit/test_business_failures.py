"""在命令边界注入故障，核验从驱动到作业终态的分类、脱敏及清理。"""

from itertools import count
from subprocess import TimeoutExpired
from types import SimpleNamespace
from uuid import uuid4

import pytest

from concuragent.domains.concurrency.business import experiment as e
from concuragent.storage.artifacts import digest
from concuragent.workspace.copy import materialize


@pytest.mark.parametrize(
    "fault,outcome,reason,batches",
    [
        ("readiness", "timeout", "app_readiness_timeout", 0),
        ("boot", "invalid", "schema_error", 0),
        ("initial_db", "invalid", "state_unreadable", 0),
        ("final_db", "invalid", "database_error", 1),
        ("db_timeout", "timeout", "TimeoutExpired", 1),
        ("redis_error", "invalid", "redis_unreadable", 1),
        ("missing_redis", "invalid", None, 2),
        ("truncated", "invalid", "invalid_observation", 2),
        ("missing_probe", "invalid", "invalid_observation", 2),
        ("one_thread", "invalid", "invalid_observation", 2),
        ("internal_error", "invalid", "invalid_observation", 2),
    ],
)
def test_failed_observation_is_never_a_business_verdict(
    tmp_path, monkeypatch, fault, outcome, reason, batches
):
    work = tmp_path / "work"
    xml = work / e.source.XML
    xml.parent.mkdir(parents=True)
    xml.write_text('<mapper><update id="updateAddLockCount">update t</update></mapper>')
    job = tmp_path / "jobs" / uuid4().hex
    job.mkdir(parents=True)
    spec = e.Business(image="build", runtime="app", driver_hash="driver")
    sent, cleaned, allocated = [], [], []

    def build(image, root, stage, *_):
        stage.mkdir()
        jar = stage.name.encode()
        (stage / "app.jar").write_bytes(jar)
        return e.maven.Bundle(sha=digest(jar), key=stage.name)

    def lease(run, attempt, drop=False):
        path = tmp_path / (e.fixtures.scope(run, attempt) + ".env")
        if drop:
            path.unlink()
        else:
            allocated.append(attempt)
            path.touch()
        return path

    def command(args, stage, *_):
        if args[1] == "run":
            return b""
        if args[1] == "inspect":
            return b"false" if fault == "boot" else b"true"
        if args[1] == "exec":
            sent.append(stage.name)
            if stage.name == "serial":
                return b"200 0000\n" * 2
            if fault == "internal_error":
                return b"200 0001\n" + b"200 0000\n" * 15
            return b"200 0000\n" * (15 if fault == "truncated" else 16)
        assert args[1] == "logs"
        if fault == "boot":
            return b"BadSqlGrammarException: private-diagnostic"
        if fault == "readiness":
            return b"CA_READY scheduling=1 consumers=0"
        lines = [e.trial.READY]
        if "parallel" in sent:
            workers = 1 if fault == "one_thread" else 8
            lines.extend(f"CA_MARK entry {i % workers}" for i in range(16))
            if fault != "missing_probe":
                lines.append("CA_MARK lock 1")
        return "\n".join(lines).encode()

    def sql(node, statement):
        assert node == "db1"
        if statement.endswith(e.fixtures.TEAM):
            return "12345678"
        assert statement.endswith(e.fixtures.OBSERVE)
        if len(sent) < len(allocated):
            return "" if fault == "initial_db" else "0 0 0"
        if fault == "final_db":
            raise RuntimeError("private-diagnostic")
        if fault == "db_timeout":
            raise TimeoutExpired("private-diagnostic", 3)
        return "1 1 1"

    def redis(op, key):
        if key.endswith(":ready"):
            return '"ok"'
        if fault == "redis_error":
            return "NOAUTH private-diagnostic"
        return "leader" if ":reservation:" in key else "0"

    monkeypatch.setattr(e, "plan", lambda _: spec)
    monkeypatch.setattr(e.lab, "check", lambda: None)
    monkeypatch.setattr(e.lab, "sql", sql)
    monkeypatch.setattr(e.lab, "redis", redis)
    monkeypatch.setattr(e.fixtures, "fixture", lambda _: None)
    monkeypatch.setattr(e.fixtures, "initialize", lambda *_: None)
    monkeypatch.setattr(e.fixtures, "allocate", lease)
    monkeypatch.setattr(e.fixtures, "LEASES", tmp_path)
    monkeypatch.setattr(e.fixtures, "replica", lambda: "caught_up")
    if fault == "missing_redis":
        monkeypatch.setattr(
            e.fixtures,
            "reservation",
            lambda _: ("unknown", "unknown") if "parallel" in sent else ("0", "leader"),
        )
    monkeypatch.setattr(e.maven, "overlay", lambda _: None)
    monkeypatch.setattr(e.maven, "instrument", lambda *_: None)
    monkeypatch.setattr(e.maven, "build", build)
    monkeypatch.setattr(e.maven, "reap", lambda _, owner: cleaned.append(owner))
    monkeypatch.setattr(
        e.maven,
        "index",
        lambda *_: [
            e.maven.Anchor(mark=k, path=p, line=1, mapped_line=2, source_hash="hash", calls=())
            for k, p in [("entry", e.source.ENTRY), ("lock", e.source.LOCK)]
        ],
    )
    monkeypatch.setattr(e.trial, "command", command)
    clock = SimpleNamespace(monotonic=count(0, 10).__next__, sleep=lambda _: None)
    monkeypatch.setattr(e.trial, "time", clock)
    result = e.experiment(
        work, job, spec, materialize(work), spec.fingerprint, lambda _: None, lambda: False
    )
    assert result.outcome == outcome and result.reason
    if reason:
        assert result.reason == reason
    assert sent == ["serial", "parallel"][:batches]
    assert result.cleanup and result.nodes[-1] == "E14" and cleaned == allocated
    assert not list(tmp_path.glob("*.env"))
    assert "private-diagnostic" not in result.model_dump_json()
    if batches == 2:
        assert result.trials[0].data.verdict == "passed"


@pytest.mark.parametrize("reply", ["", "NULL", "2", TimeoutExpired("replica", 3), RuntimeError()])
def test_missing_replication_signal_is_not_measured_lag(monkeypatch, reply):
    def sql(node, statement):
        if node == "db1":
            return "abcd:1-2"
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(e.lab, "sql", sql)
    assert e.fixtures.replica() == "unavailable"
