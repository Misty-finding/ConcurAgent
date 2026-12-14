from pathlib import Path
from subprocess import CompletedProcess

import pytest

from concuragent.infra import lab
from concuragent.infra.lease import lease
from concuragent.infra.profiles import Project


def test_lease_recovery_and_scoped_cleanup(tmp_path):
    p = Project.load(Path("configs/projects/group-buy.toml"))
    name = p.namespace("r", "a")
    events = []

    def send(*args, **kwargs):
        events.append(args)
        if args[0] == "db1" and args[1].startswith("SELECT"):
            return "0"
        if args[:2] == ("ACL", "GETUSER"):
            return ""
        if args[:2] == ("ACL", "DELUSER") or args[0] == "UNLINK":
            return "1"
        if args[0] == "--scan":
            return args[2][:-1] + "key" if ("delete_user", name) in events else ""
        return "OK"

    def act(drop=False):
        return lease(p, "r", "a", tmp_path, drop, send, send, send)

    path = act()
    assert name in path.read_text()
    assert act() == path
    assert events.count(("add_vhost", name)) == 1
    saved = path.read_bytes()
    path.write_text("LAB_SCOPE=foreign")
    with pytest.raises(RuntimeError, match="configuration"):
        act(True)
    path.write_bytes(saved)
    act(True)
    assert not path.exists()
    assert [x for x in events if x[0] == "UNLINK"] == [
        ("UNLINK", name + ":key"),
        ("UNLINK", "redisson_unlock_latch:{" + name + ":key"),
    ] * 3
    with pytest.raises(RuntimeError, match="no local"):
        act(True)


@pytest.mark.parametrize("bad", ["redis", "mq", "db", "exec", ""])
def test_lab_health_and_compose_isolation(monkeypatch, bad):
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "other")

    def invoke(args, **kw):
        assert "COMPOSE_PROJECT_NAME" not in kw["env"]
        assert str(lab.LAB / "compose.yaml") in args
        if "db2" in args:
            out = "OFF" if bad == "db" else ("1" if "read_only" in kw["input"] else "ON\nON")
        elif "redis-cli" in args:
            out = (
                "" if bad == "redis" else "cluster_state:ok\ncluster_slots_ok:16384\ncluster_size:3"
            )
        else:
            out = "rabbit@mq1 rabbit@mq2" + ("" if bad == "mq" else " rabbit@mq3")
        return CompletedProcess(args, int(bad == "exec"), out, "error")

    monkeypatch.setattr(lab.subprocess, "run", invoke)
    if bad:
        with pytest.raises(RuntimeError):
            lab.check()
    else:
        lab.check()
