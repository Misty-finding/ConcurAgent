"""只在明确提供受信业务输入的本地 Docker 主机运行。"""

import os
from pathlib import Path
from uuid import uuid4

import pytest

from concuragent.domains.concurrency.business import fixtures
from concuragent.domains.concurrency.business.contract import plan
from concuragent.domains.concurrency.business.experiment import experiment
from concuragent.workspace.copy import materialize


@pytest.mark.docker
def test_dirty_business_fixture(tmp_path):
    root = os.environ.get("CONCURAGENT_BUSINESS_ROOT")
    if not root:
        pytest.skip("set CONCURAGENT_BUSINESS_ROOT to the trusted group-buy-market module")
    work = tmp_path / "work"
    snapshot = materialize(Path(root), work, maven=True)
    job = tmp_path / "jobs" / uuid4().hex
    job.mkdir(parents=True)
    spec = plan("dirty")
    nodes = []
    result = experiment(work, job, spec, snapshot, spec.fingerprint, nodes.append, lambda: False)
    assert result.outcome == "invalid" and result.reason == "dirty_initial_state", result
    assert result.cleanup and "E10" not in nodes
    owner = (job / "serial.started").read_text()
    name = fixtures.scope(tmp_path.name, owner)
    assert not (fixtures.LEASES / (name + ".env")).exists()
    assert materialize(work) == snapshot
