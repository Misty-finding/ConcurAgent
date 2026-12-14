from pathlib import Path

import pytest

from concuragent.infra.lease import lease
from concuragent.infra.profiles import Project


def test_failure_rolls_back_only_created_resources(tmp_path: Path) -> None:
    profile = Project.load(Path("configs/projects/orders.toml"))
    calls = []

    def run(*args, **kw):
        calls.append((args, kw))
        return "ERR" if kw.get("node") == "redis2" else "OK"

    with pytest.raises(RuntimeError, match="ACL setup failed"):
        lease(profile, "run", "trial", tmp_path, False, run, run, run)
    assert [a[0] for a, _ in calls[-5:]] == ["ACL", "delete_user", "delete_vhost", "db1", "db1"]
    assert calls[-5][1]["node"] == "redis1"
    assert not list(tmp_path.iterdir())
