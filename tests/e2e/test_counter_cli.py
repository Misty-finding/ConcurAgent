"""通过正式命令审批一次计数器诊断，再离线复算报告。"""

import json
import sys
from pathlib import Path

import pytest

from concuragent.app.main import main
from concuragent.domains.concurrency import build, experiments
from concuragent.execution import worker
from concuragent.runtime import session

ROOT = Path(__file__).parents[2] / "examples/counter"


def test_offline_counter_control_cannot_confirm_race(tmp_path, monkeypatch, capsys):
    """只替换工具链和驱动输出，验证旧计数器与 P5.2 共用的审批、签收和裁决。"""
    attempts = []

    def compile_fixture(stage, image, owner, tool, *args, **kwargs):
        if tool == "jar":
            (stage / "counter.jar").write_bytes(b"synthetic-counter")
        else:
            assert (stage / "CounterService.java").read_bytes() == (
                ROOT / "CounterService.java"
            ).read_bytes()

    def observe(stage, image, attempt, *args):
        mode, seed = args[-2:]
        attempts.append(attempt)
        return json.dumps(
            dict(
                mode=mode,
                seed=int(seed),
                initial=0,
                completed=24,
                hits=24,
                threads=1 if mode == "serial" else 8,
                actual=3 if mode == "controlled" else 24,
            )
        ).encode()

    async def supervise(state, log, job):
        await worker.process(state, job)

    monkeypatch.setattr(session, "supervise", supervise)
    monkeypatch.setattr(build, "command", lambda args, cwd: b"synthetic-17")
    monkeypatch.setattr(build, "jdk", lambda name: name)
    monkeypatch.setattr(build, "java", compile_fixture)
    monkeypatch.setattr(experiments, "java", observe)

    def invoke(*args):
        monkeypatch.setattr(
            sys, "argv", ["concuragent", *args, "--state-dir", str(tmp_path), "--json"]
        )
        assert main() == 0
        return json.loads(capsys.readouterr().out)

    state = invoke("counter", "--demo", "--backend", "local", "--root", str(ROOT))
    key = state["run_id"]
    assert not attempts
    invoke("approve", key, state["approval"]["action_hash"])
    data = invoke("report", key)
    assert [f["verdict"] for f in data["findings"]] == ["candidate", "inconclusive", "inconclusive"]
    assert len(set(attempts)) == len(attempts) == 6
    assert data["real_requests"] == 0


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
