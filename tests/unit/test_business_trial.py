from pathlib import Path

import pytest

from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.business import fixtures as f
from concuragent.domains.concurrency.business import trial as t
from concuragent.storage.artifacts import digest


def test_schema_only_extracts_pinned_ddl(tmp_path, monkeypatch):
    p = tmp_path / f.SCHEMA
    p.parent.mkdir(parents=True)
    ddl = "CREATE TABLE sample (id int\n) ENGINE=InnoDB;\n"
    p.write_text(ddl)
    with pytest.raises(RunError, match="schema_drift"):
        f.fixture(tmp_path)
    monkeypatch.setattr(f, "DDL_HASH", digest(ddl.encode()))
    with pytest.raises(RunError, match="schema_incomplete"):
        f.fixture(tmp_path)
    data = ddl * 10 + "DROP DATABASE original;"
    p.write_text(data)
    monkeypatch.setattr(f, "DDL_HASH", digest(data.encode()))
    sent = []
    monkeypatch.setattr(f.lab, "sql", lambda db, sql: sent.append((db, sql)))
    name = f.scope("a", "b")
    f.initialize(tmp_path, name, dirty=True)
    db, sql = sent[0]
    assert db == "db1" and sql.startswith("USE " + name)
    assert "DROP" not in sql and "goods_image_url" in sql and "dirty" in sql
    with pytest.raises(RunError, match="invalid_namespace"):
        f.query("other", "SELECT 1")


@pytest.mark.parametrize(
    "team,key,token,error",
    [
        ("12345678", "0", "leader", ""),
        ("", "", "", ""),
        ("a:b", "", "", "invalid_team"),
        ("12345678", "ERR", "", "redis_unreadable"),
    ],
)
def test_reservation(monkeypatch, team, key, token, error):
    monkeypatch.setattr(f.lab, "sql", lambda *_: team)
    monkeypatch.setattr(f.lab, "redis", lambda op, k: token if "reservation" in k else key)
    if error:
        with pytest.raises(RunError, match=error):
            f.reservation(f.scope("run", "attempt"))
    else:
        assert f.reservation(f.scope("run", "attempt")) == (key or "absent", token or "absent")


def test_replica_signal_is_independent(monkeypatch):
    for raw, ack, result in [
        ("bad!", "0", "unavailable"),
        ("a:1", "1", "lag"),
        ("a:1", "0", "caught_up"),
    ]:
        monkeypatch.setattr(f.lab, "sql", lambda db, _, r=raw, a=ack: r if db == "db1" else a)
        assert f.replica() == result


@pytest.mark.parametrize(
    "fault",
    ["", "dirty_initial_state", "app_exited", "redis_binding_missing", "jar_changed", "redis_acl"],
)
def test_trial_checks_before_http_and_returns_diagnostic(tmp_path: Path, monkeypatch, fault):
    (tmp_path / "app.jar").write_bytes(b"bad" if fault == "jar_changed" else b"jar")
    bundle = t.maven.Bundle(sha=digest(b"jar"), key="key")
    sent = []

    def cmd(args, *_):
        sent.append(args[1])
        return {
            "run": b"",
            "inspect": b"false" if fault == "app_exited" else b"true",
            "logs": (t.READY + "\n" + ("NOPERM" if fault == "redis_acl" else "")).encode(),
            "exec": b"200 0000\n200 0000",
        }[args[1]]

    monkeypatch.setattr(t, "command", cmd)
    monkeypatch.setattr(f, "lease", lambda *a: tmp_path / "lease.env")
    monkeypatch.setattr(f, "initialize", lambda *_: None)
    monkeypatch.setattr(
        f.lab, "redis", lambda *_: "" if fault == "redis_binding_missing" else '"ok"'
    )
    monkeypatch.setattr(
        f,
        "query",
        lambda *_: "1 1 1" if "exec" in sent or fault == "dirty_initial_state" else "0 0 0",
    )
    monkeypatch.setattr(f, "replica", lambda: "lag")
    monkeypatch.setattr(f, "reservation", lambda _: ("0", "leader"))

    def drive():
        return t.drive(tmp_path, tmp_path, "r", "a" * 32, "i", bundle, "serial", sent.append)

    if fault == "dirty_initial_state":
        obs = drive()
        assert obs.diagnostic == fault and obs.initial.locks == 1
        assert obs.verdict == "invalid" and obs.actual is None and "exec" not in sent
    elif fault and fault != "redis_acl":
        with pytest.raises(RunError, match=fault):
            drive()
        assert "exec" not in sent
    else:
        obs = drive()
        assert obs.verdict == ("invalid" if fault else "passed")
        assert obs.background_verified and obs.replica == "lag" and obs.diagnostic == fault
        assert sent.index("E10") < sent.index("exec") < sent.index("E11")
