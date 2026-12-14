"""本地专用集群：一份租约回收中断，不能破坏同名表和同名键的另一份租约。"""

from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4

import pytest

from concuragent.infra import lab
from concuragent.infra.lease import _check_empty, _mq_exists, lease
from concuragent.infra.profiles import Project


@pytest.mark.docker
def test_retry_partial_release_preserves_other_project():
    run = uuid4().hex
    trial = "retry"
    folder = lab.ENV.parent / "leases"
    first, second = [
        Project.load(Path(f"configs/projects/{item}.toml")) for item in ("group-buy", "orders")
    ]

    def act(project, drop):
        return lease(project, run, trial, folder, drop, lab.sql, lab.mq, lab.redis)

    def namespace(project):
        return project.namespace(run, trial)

    def release(project, path):
        if path.is_file():
            act(project, True)
        assert not path.exists()
        _check_empty(project, namespace(project), lab.sql, lab.mq, lab.redis)

    with ExitStack() as cleanup:
        for project in (first, second):
            name = namespace(project)
            path = folder / (name + ".env")
            assert not path.exists()
            cleanup.callback(release, project, path)
            assert act(project, False) == path
            assert _mq_exists(lab.mq, "vhost", name) and _mq_exists(lab.mq, "user", name)
            assert lab.redis("SET", name + ":sample", project.project) == "OK"
            lab.sql(
                "db1", f"CREATE TABLE {name}.sample(num INT); INSERT INTO {name}.sample VALUES(1);"
            )
        lab.mq("delete_user", namespace(first))
        assert not act(first, True).exists()
        sibling = namespace(second)
        assert lab.redis("GET", sibling + ":sample") == second.project
        assert lab.sql("db1", f"SELECT COUNT(*) FROM {sibling}.sample;") == "1"
        assert _mq_exists(lab.mq, "vhost", sibling) and _mq_exists(lab.mq, "user", sibling)
