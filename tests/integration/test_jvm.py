"""真实禁网 JVM / RAPID 工件回放，原始输入见 docs/p5-acceptance.md。"""

import json
from pathlib import Path

import pytest

from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.contracts import Capture
from concuragent.domains.concurrency.jvm import analysis, capture, tools, trace
from concuragent.storage.artifacts import get, put


@pytest.fixture
def archive(tmp_path):
    content = json.loads((Path(__file__).parents[1] / "fixtures/p5-threads.json").read_text("utf8"))
    obj = tmp_path / "objects"
    for ref, data in content["objects"].items():
        assert put(obj, data) == ref
    ref = content["root"]
    batch = json.loads(get(obj, ref))
    config = Capture.model_validate(batch["config"])
    return obj, ref, batch, config


def test_replay_real_jvm_without_engine(archive, monkeypatch):
    obj, ref, batch, config = archive
    monkeypatch.setattr(tools, "analyze", lambda *_: pytest.fail("replayed engine"))
    args = (obj, ref, config, batch["run_id"], batch["job_id"], batch["contract_hash"])
    checks = {r["case"]: r for r in analysis.inspect(*args)["cases"]}
    assert [r["line"] for r in checks["plain"]["witness"]] == [10, 9]
    assert checks["plain"]["verdict"] == "confirmed"
    assert checks["region"]["cycle"] == [[2, 6], [6, 9]]
    for case in ("monitor", "distinct", "publication", "region"):
        assert checks[case]["verdict"] == "not_reproduced"
    assert checks["gap"]["reason"] == "thread_gap"
    assert checks["limited"]["reason"] == "incomplete_trace"
    with pytest.raises(RunError, match="trace_mismatch"):
        analysis.inspect(*args[:-1], "foreign")
    (obj / batch["trials"][0]["files"]["jvm-events.jsonl"]).unlink()
    with pytest.raises(RunError, match="missing_artifact"):
        analysis.inspect(*args)


@pytest.mark.parametrize(
    "mutation",
    ["sequence", "thread_sequence", "object_id", "location", "field", "engine", "missing"],
)
def test_forged_trace_cannot_confirm(archive, mutation):
    obj, ref, batch, cfg = archive
    trial = batch["trials"][0]
    files = trial["files"]
    data = [json.loads(line) for line in get(obj, files[trace.FILES[3]]).splitlines()]
    if mutation == "engine":
        hb = trial["engines"]["HB"]
        hb["stdout_ref"] = put(obj, "Race detected at event 5\n")
    elif mutation == "missing":
        trial["engines"]["HB"] = {
            "error": "engine_missing",
            **{
                k: v
                for k, v in trial["engines"]["HB"].items()
                if k in {"map_ref", "projection_ref"}
            },
        }
    else:
        if mutation == "field":
            data[4]["variable"] = "sample.ThreadCase.other:I"
        elif mutation == "object_id":
            for r in data[4:6]:
                r["object_id"] = 99
        else:
            data[4][mutation] = 999
        raw = "".join(json.dumps(r) + "\n" for r in data)
        files[trace.FILES[3]] = put(obj, raw)
        meta = json.loads(get(obj, files[trace.FILES[0]]))
        files[trace.FILES[0]] = put(obj, json.dumps(dict(meta, bytes=len(raw))))
    result = analysis.evaluate(obj, cfg, trial, get(obj, cfg.fixture), batch["class_sha"], None)
    assert result["verdict"] == "inconclusive" and not result["witness"]


def test_agent_output_is_bound_to_fresh_attempt(tmp_path, archive, monkeypatch):
    obj, _, batch, cfg = archive
    jar = tmp_path / "tool.jar"
    jar.write_bytes(b"other")
    monkeypatch.setattr(tools, "AGENT", jar)
    stage = tmp_path / "stage"
    stage.mkdir()
    with pytest.raises(RunError, match="agent_changed"):
        tools.install(stage, cfg, "e" * 32, "sample/ThreadCase", "plain")
    with pytest.raises(RunError, match="engine_missing"):
        tools.analyze(stage, cfg.model_copy(update={"engine": ""}), "e" * 32, "")
    with pytest.raises(RunError, match="engine_missing"):
        tools.analyze(stage, cfg, "e" * 32, "", "unknown")
    job = tmp_path / "jobs" / batch["job_id"]
    job.mkdir(parents=True)
    (job / "threads.started").write_text(batch["contract_hash"])
    with pytest.raises(RunError, match="unknown_attempt"):
        capture.experiment(job, cfg, batch["contract_hash"], lambda: None)
