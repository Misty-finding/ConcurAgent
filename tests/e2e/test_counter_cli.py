"""通过正式命令审批一次计数器诊断，再离线复算报告。"""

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
        output = capsys.readouterr()
        if "--allow-edit" in args:
            assert "已忽略" in output.err
        return json.loads(output.out) if as_json else output.out

    counter = ("counter", "--demo", "--backend", "local", "--root", str(ROOT))
    static = invoke(*counter, "--goal", "inspect")
    assert static["status"] == "completed" and static["verification"] == "cited"
    assert [r["tool"] for r in static["receipts"]] == ["read"] and "jobs" not in static
    assert "静态检查" in invoke("report", static["run_id"], as_json=False)

    task = invoke(*counter, "--allow-edit", "--allow-test")
    key = task["run_id"]
    assert task["status"] == "waiting" and "jobs" not in task
    assert task["approval"]["action"]["tool"] == "experiment"
    task = invoke("approve", key, task["approval"]["action_hash"])
    assert task["status"] == "completed" and task["real_requests"] == 0
    assert [r["tool"] for r in task["receipts"]] == ["read", "experiment"]
    assert task["revision"] == static["revision"]
    raw = invoke("report", key)
    assert [e["outcome"] for e in raw["experiments"]] == ["violated"]
    assert raw["findings"][0]["verdict"] == raw["recomputed"] == "candidate"
    text = invoke("report", key, as_json=False)
    assert "candidate" in text and "controlled" in text and "```diff" not in text
    trace = invoke("trace", key)
    assert len(trace["jobs"]) == 1
    assert sum(e["node"] == "E14" for e in trace["experiment_events"]) == 1
    ref = raw["receipts"][1]["result_ref"]
    assert json.loads(invoke("evidence", key, ref)["text"])["outcome"] == "violated"
    assert (
        invoke("counter", "--root", str(ROOT), code=1)["error"] == "explicit_model_budget_required"
    )
