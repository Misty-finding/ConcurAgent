"""固定存档替代进程 I/O。校验审批、worker、收集、清理与复算。"""

import json
from pathlib import Path

from concuragent.app.control import approve
from concuragent.contracts.agent import AgentSpec
from concuragent.domains.concurrency import build, experiments
from concuragent.domains.concurrency.jvm import capture, tools, trace
from concuragent.execution import worker
from concuragent.reports.experiment import markdown, report
from concuragent.reports.session import query
from concuragent.runtime import session
from concuragent.runtime.start import start_agent
from concuragent.storage.artifacts import get
from tests.integration import test_jvm, test_matrix

archive = test_jvm.archive
market = test_matrix.market
lab = test_matrix.lab


async def test_same_run_controls_have_separate_findings(tmp_path, archive, monkeypatch):
    objects, _, batch, _ = archive
    root = Path(__file__).parents[2] / "examples/counter"
    config = AgentSpec(
        prompt="丢更新与独立对照",
        model="demo",
        endpoint="https://offline.invalid",
        counter="docker",
        collect_jvm=True,
    )
    jar = tmp_path / "agent.jar"
    jar.write_bytes(b"fixture")
    engine = tmp_path / "rapid"
    engine.mkdir()
    for n in tools.NAMES:
        (engine / n).write_bytes(n.encode())
    monkeypatch.setattr(tools, "ENGINE", engine)
    monkeypatch.setattr(tools, "AGENT", jar)
    monkeypatch.setattr(build, "command", lambda *_: b"sha256:" + b"1" * 64)
    monkeypatch.setattr(
        build, "java", lambda stage, *args, **kwargs: (stage / "counter.jar").write_bytes(b"demo")
    )

    def counter(stage, image, attempt, *args):
        mode, seed = args[-2:]
        return json.dumps(
            dict(
                mode=mode,
                seed=int(seed),
                initial=0,
                completed=24,
                hits=24,
                threads=1 if mode == "serial" else 8,
                actual=24,
            )
        ).encode()

    monkeypatch.setattr(experiments, "java", counter)

    def compile_case(args, stage):
        (stage / "sample").mkdir()
        (stage / "sample/ThreadCase.class").write_bytes(b"demo")

    monkeypatch.setattr(capture, "command", compile_case)
    monkeypatch.setattr(capture, "jdk", lambda n: n)
    calls = []

    def replay(args, stage, timeout):
        calls.append(args)
        assert "--network=none" in args and "--read-only" in args
        if stage.name in ("HB", "SHB", "Aerodrome"):
            trial = next(t for t in batch["trials"] if t["case"] == stage.parent.name)
            output = trial["engines"][stage.name]
            assert (stage / "input.std").read_text() == get(objects, output["projection_ref"])
            return get(objects, output["stdout_ref"]).encode()
        trial = next(t for t in batch["trials"] if t["case"] == stage.name)
        if "CCT_OUTPUT_DIR=/trace" in args:
            from concuragent.storage.artifacts import digest

            config = dict(
                line.split("=", 1) for line in (stage / "agent.properties").read_text().splitlines()
            )
            for name in trace.FILES:
                raw = get(objects, trial["files"][name])
                raw = raw.replace(trial["attempt"], config["attempt"]).replace(
                    batch["class_sha"], digest(b"demo")
                )
                (stage / "trace" / name).write_bytes(raw.encode())
        return b"2"

    monkeypatch.setattr(tools, "command", replay)

    async def supervise(home, log, job):
        await worker.process(home, job)

    monkeypatch.setattr(session, "supervise", supervise)
    home = tmp_path / "home"
    key = await start_agent(home, root, config, tokens=40000, turns=6)
    await session.execute(home, key)
    pending = (await query(home, key))["approval"]
    assert pending["capture"]["target"] == "threads" and not calls
    await approve(home, key, pending["action_hash"], "allow")
    await session.execute(home, key)
    count = len(calls)
    assert count == 24
    data = await report(home, key)
    assert data["status"] == "completed"
    assert [f["verdict"] for f in data["findings"]] == ["not_reproduced", "confirmed", "confirmed"]
    assert "ThreadCase.java" in markdown(data)
    experiment = data["experiments"][0]
    for ref in (experiment["jvm_ref"], experiment["jvm"]["source_ref"]):
        assert (await query(home, key, "evidence", ref=ref))["ref"] == ref
    assert len(calls) == count


async def test_service_capture_missing_blocks_only_jvm(tmp_path, monkeypatch, lab):
    from tests.integration.test_matrix import launch

    jar = tmp_path / "tool.jar"
    jar.write_bytes(b"fixture")
    monkeypatch.setattr(tools, "AGENT", jar)
    folder, data = await launch(tmp_path / "home", lab, repeats=1, collect=True)
    (job,) = data["experiments"]
    assert [p["collect_jvm"] for p in job["pairs"]] == [False, True]
    assert all(c["status"] == "incomplete" for c in job["captures"])
    assert data["recomputed"] == "not_reproduced"
    assert data["findings"][1]["verdict"] == "inconclusive"
    assert "incomplete_trace" in markdown(data)
    assert folder.name == data["run_id"]
