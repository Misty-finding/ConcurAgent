"""通过正式命令进行审批、复现、补丁、复测和离线报告回查。"""

import json
import sys
from pathlib import Path

import pytest

from concuragent.app.main import main

ROOT = Path(__file__).parents[2] / "examples/counter"


@pytest.mark.jvm
def test_counter_cli_with_approval_and_report(tmp_path, monkeypatch, capsys):
    def invoke(*args, code=0, as_json=True):
        flags = ["--json"] if as_json else []
        monkeypatch.setattr(
            sys, "argv", ["concuragent", *args, "--state-dir", str(tmp_path), *flags]
        )
        assert main() == code
        out = capsys.readouterr().out
        return json.loads(out) if as_json else out

    task = invoke("counter", "--demo", "--backend", "local", "--root", str(ROOT))
    key = task["run_id"]
    for tool in ("experiment", "edit", "experiment"):
        assert task["status"] == "waiting" and task["approval"]["action"]["tool"] == tool
        task = invoke("approve", key, task["approval"]["action_hash"])
    assert task["status"] == "completed" and task["real_requests"] == 0
    raw = invoke("report", key)
    assert [e["outcome"] for e in raw["experiments"]] == ["violated", "passed"]
    text = invoke("report", key, as_json=False)
    assert "+    public synchronized" in text and "controlled" in text
    trace = invoke("trace", key)
    assert len(trace["jobs"]) == 2
    assert sum(e["node"] == "E14" for e in trace["experiment_events"]) == 2
    ref = raw["receipts"][1]["result_ref"]
    assert json.loads(invoke("evidence", key, ref)["text"])["outcome"] == "violated"
    assert (
        invoke("counter", "--root", str(ROOT), code=1)["error"] == "explicit_model_budget_required"
    )
