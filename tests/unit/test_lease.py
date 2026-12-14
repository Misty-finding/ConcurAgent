from pathlib import Path

import pytest

from concuragent.infra.lease import lease
from concuragent.infra.profiles import Project


def test_failure_rolls_back_only_created_resources(tmp_path: Path) -> None:
    profile = Project.load(Path("configs/projects/orders.toml"))
    calls = []

    def run(*args, **kw):
        calls.append((args, kw))
        if args[0] == "db1" and args[1].startswith("SELECT"):
            return "0"
        if args[0] == "--scan" or args[:2] == ("ACL", "GETUSER"):
            return ""
        if args[:2] == ("ACL", "DELUSER"):
            return "1"
        return "ERR" if kw.get("node") == "redis2" else "OK"

    with pytest.raises(RuntimeError, match="ACL setup failed"):
        lease(profile, "run", "trial", tmp_path, False, run, run, run)
    start = next(i for i, (a, _) in enumerate(calls) if a[:2] == ("ACL", "DELUSER"))
    undone = calls[start : start + 5]
    assert [a[0] for a, _ in undone] == ["ACL", "delete_user", "delete_vhost", "db1", "db1"]
    assert undone[0][1]["node"] == "redis1"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("service", ["mysql", "redis", "rabbitmq"])
def test_existing_unleased_names_are_never_adopted(tmp_path, service):
    project = Project(project="orders", lab="concuragent-lab", services=(service,))
    name = project.namespace("r", "t")
    calls = []

    def occupied(*args, **kw):
        calls.append(args)
        return name

    with pytest.raises(RuntimeError, match="namespace not empty"):
        lease(project, "r", "t", tmp_path, False, occupied, occupied, occupied)
    assert not list(tmp_path.iterdir()) and len(calls) == 1
    assert calls[0][0] in {"db1", "list_users", "ACL"}


@pytest.mark.parametrize("failure", ["acl", "unlink", "foreign", "mq"])
def test_incomplete_release_can_only_be_retried_not_reused(tmp_path, failure):
    project = Project(project="orders", lab="concuragent-lab", services=("redis", "rabbitmq"))
    name = project.namespace("run", "trial")
    users = set()
    calls = []
    fault = ""

    def run(*args, **kw):
        calls.append(args)
        if args[0] == "add_user":
            users.add(name)
        if args[0] == "list_users":
            return "\n".join(users)
        if args[0] == "delete_user":
            if fault == "mq" or name not in users:
                raise RuntimeError("mq unavailable or missing")
            users.remove(name)
        if args[:2] == ("ACL", "SETUSER"):
            return "OK"
        if args[:2] == ("ACL", "DELUSER"):
            return "ERR" if fault == "acl" else "1"
        if args[0] == "--scan" and fault in {"unlink", "foreign"}:
            return "other:key" if fault == "foreign" else name + ":key"
        if args[0] == "UNLINK":
            return "NOAUTH"
        return ""

    def act(drop=False):
        return lease(project, "run", "trial", tmp_path, drop, run, run, run)

    path = act()
    fault = failure
    with pytest.raises(RuntimeError):
        act(True)
    assert ("UNLINK", "other:key") not in calls
    assert "LAB_PENDING=1" in path.read_text() and "PASSWORD" not in path.read_text()
    with pytest.raises(RuntimeError, match="incomplete lease"):
        act()
    fault = ""
    act(True)
    assert not users and not path.exists()


def test_acquire_timeout_retains_ownership_for_reconciliation(tmp_path):
    from subprocess import TimeoutExpired

    project = Project(project="orders", lab="concuragent-lab", services=("mysql",))
    name = project.namespace("run", "trial")
    path = tmp_path / (name + ".env")
    calls = []

    def run(node, query):
        calls.append(query)
        if query.startswith("CREATE DATABASE"):
            assert "LAB_PENDING=1" in path.read_text()
            raise TimeoutExpired("mysql", 30)
        return "0"

    with pytest.raises(TimeoutExpired):
        lease(project, "run", "trial", tmp_path, False, run, run, run)
    lease(project, "run", "trial", tmp_path, True, run, run, run)
    assert not path.exists() and f"DROP DATABASE IF EXISTS {name}" in calls[-1]
