"""合成 Java 工程、包和业务回执；不启动 Docker、服务或实际 HTTP。"""

import json
import os
import sys
from io import BytesIO
from zipfile import ZipFile

import pytest

from concuragent.app.control import approve
from concuragent.app.main import main
from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.business import (
    contract,
    fixtures,
    maven,
    review,
    source,
    trial,
)
from concuragent.domains.concurrency.study import audit, catalog, observe, runner, schedule
from concuragent.execution import worker
from concuragent.reports.experiment import markdown, report
from concuragent.reports.session import query
from concuragent.runtime import session
from concuragent.runtime.start import start_agent
from concuragent.storage.artifacts import digest, get, put
from concuragent.storage.gc import collect_orphans
from concuragent.workspace.copy import materialize
from tests.integration import test_study

market = test_study.market


def package(root, stage):
    magic = bytes.fromhex("cafebabe")
    with ZipFile(stage / "app.jar", "w") as jar:
        jar.writestr("META-INF/MANIFEST.MF", "Start-Class: cn.bugstack.Application")
        for name in ("Drive", "Application", "Intervals"):
            jar.writestr(f"BOOT-INF/classes/cn/bugstack/{name}.class", magic)
        for _, path, _ in maven.TARGETS:
            module, rel = path.split("/src/main/java/")
            data = BytesIO()
            code = (root / path).read_bytes()
            with ZipFile(data, "w") as dep:
                dep.writestr(rel.replace(".java", ".class"), magic + code)
                if b"CA_PROBE" in code:
                    dep.writestr(rel.rsplit("/", 1)[0] + "/CA_PROBE.class", magic)
            jar.writestr(f"BOOT-INF/lib/{module}-1.jar", data.getvalue())


def observation(folder, slot, attempt, locks):
    width = slot["width"]
    seed = observe.seed(slot["cct_seed"])
    driver = [f'CA_DRIVER {slot["mode"]} {width} - lock {attempt}']
    intervals, hits = [], []
    ref = slot["instrumentation_ref"]
    points = [json.loads(line) for line in get(folder / "objects", ref).splitlines()] if ref else []
    for i in range(16):
        thread = i % width + 1
        start = (i // width + 1) * 100
        uid = digest(f"{attempt}/{i}".encode())[:32]
        driver.append(f"{uid} 200 0000")
        intervals.append(
            f"CA_INTERVAL {attempt} {uid} {thread} {start} {start+50} {review.BODY_HASH} 200 {seed} "
            "/api/v1/gbm/trade/lock_market_pay_order"
        )
        for point in points:
            decision = "disabled 0 0"
            if point["action"] == "MARK_CCT":
                decision = "delay 1000 1000" if i < 8 else "skipped_budget 1000 0"
            hits.append(
                f'CA_HIT {attempt} {point["site_id"]} {thread} {i+1} {seed} {decision} 123 false'
            )
    return dict(
        initial="0 0 0",
        driver="\n".join(driver),
        elapsed_ms=20,
        intervals=intervals,
        hits=hits,
        final=f"1 1 {locks}",
        stock="0",
        reservation="leader",
        replica="caught_up",
        ready=True,
        diagnostic="",
    )


@pytest.fixture
def lab(market, monkeypatch):
    folder, _ = market
    root = folder / "work"
    (root / "pom.xml").write_text(
        "<project><artifactId>group-buy-market</artifactId>"
        "<modules><module>group-buy-market-app</module></modules></project>"
    )
    (root / maven.BOOT / "config").mkdir(parents=True)
    (root / maven.BOOT / "config/RedisClientConfig.java").write_text("class RedisClientConfig {}")
    (root / "group-buy-market-app/pom.xml").write_text(
        "<project><artifactId>group-buy-market-app</artifactId>"
        "<mainClass>cn.bugstack.Application</mainClass></project>"
    )
    dcc = root / maven.DCC
    dcc.parent.mkdir(parents=True)
    dcc.write_text("".join(f'@DCCValue("x:{i}") private String x{i};\n' for i in range(5)))
    with (root / source.REPO).open("ab") as f:
        f.write(b"// queryMarketPayOrderEntityByOutTradeNo(\n")
    builds, sent, cleaned = [], [], []
    violations = set()

    def build(image, work, stage, *args):
        builds.append(stage.name)
        package(work, stage)

    def drive(folder, stage, bundle, plan, slot, attempt, phase):
        phase("E10")
        sent.append(attempt)
        return observation(folder, slot, attempt, 2 if slot["slot_id"] in violations else 1)

    async def supervise(state, log, job):
        await worker.process(state, job)

    monkeypatch.setattr(
        contract,
        "plan",
        lambda case: contract.Business(
            case=case, image="image", runtime="runtime", driver_hash="test"
        ),
    )
    monkeypatch.setattr(session, "supervise", supervise)
    monkeypatch.setattr(runner.lab, "check", lambda: None)
    monkeypatch.setattr(fixtures, "fixture", lambda work: "synthetic")
    monkeypatch.setattr(maven, "isolated", build)
    monkeypatch.setattr(runner, "drive", drive)
    monkeypatch.setattr(trial, "cleanup", lambda run, job, attempt: cleaned.append(attempt))
    return root, builds, sent, cleaned, violations


async def launch(home, lab, seeds=(), repeats=2, target="lock", collect=False):
    root, builds, sent, _, _ = lab
    snapshot = materialize(root)
    spec = AgentSpec(
        prompt="合成样例",
        model="demo",
        endpoint="https://offline.invalid",
        business="original",
        matrix=target,
        collect_jvm=collect,
        cct_seeds=seeds,
        repeats=repeats,
    )
    run = await start_agent(home, root, spec, tokens=40000, turns=8)
    await session.execute(home, run)
    state = await query(home, run)
    assert not sent and not builds and "jobs" not in state and not state["error"], state
    approval = state["approval"]
    folder = session.run_folder(home, run)
    plan = schedule.load(folder, approval["matrix"]["plan_hash"])
    assert plan.slots * (17 if target == "settlement" else 16) == approval["matrix"]["requests"]
    await approve(home, run, approval["action_hash"], "allow")
    await session.execute(home, run)
    state = await query(home, run)
    assert state["status"] == "completed", state["error"]
    assert materialize(root) == snapshot and not state["real_requests"]
    return folder, await report(home, run)


async def test_matrix_replays_raw_pairs(tmp_path, lab):
    _, builds, sent, cleaned, violations = lab
    violations.update(["plain-None-1-parallel", "plain-None-2-parallel"])
    folder, data = await launch(tmp_path / "home", lab, (17,))
    assert data["recomputed"] == "confirmed", data["findings"][0]["gaps"]
    assert len(builds) == 1 and len(set(sent)) == 4 and sent == cleaned
    (job,) = data["experiments"]
    assert len(job["skipped"]) == 12 and len(job["trials"]) == 4
    assert "串行 16" in markdown(data)
    raw = job["trials"][0]["raw_ref"]
    result = observe.Result.model_validate_json(get(folder / "objects", job["result_ref"]))
    damaged = result.model_copy(update={"skipped": result.skipped[1:]})
    with pytest.raises(RunError, match="matrix_coverage"):
        audit.inspect(folder / "objects", damaged)
    with pytest.raises(RunError, match="matrix_coverage"):
        audit.inspect(folder / "objects", result.model_copy(update={"cleanup": False}))
    first = result.trials[0]
    job_path = folder / "jobs" / job["job_id"]
    done = job_path / (first.slot_id + ".done")
    done.write_bytes(b"f" * 32)
    with pytest.raises(RunError, match="missing_cleanup"):
        await report(tmp_path / "home", folder.name)
    done.write_bytes(first.attempt_id.encode())
    unrelated = put(folder / "objects", "not a receipt")
    with pytest.raises(RunError, match="unknown_receipt"):
        await query(tmp_path / "home", folder.name, "evidence", ref=unrelated)
    for obj in (folder / "objects").iterdir():
        os.utime(obj, (1, 1))
    assert await collect_orphans(tmp_path / "home") > 0
    assert not (folder / "objects" / unrelated).exists()
    assert await report(tmp_path / "home", folder.name) == data
    evidence = await query(tmp_path / "home", folder.name, "evidence", ref=raw)
    assert json.loads(evidence["text"])["slot_id"] == job["trials"][0]["slot_id"]
    (folder / "objects" / raw).write_bytes(b"{}")
    with pytest.raises(RunError, match="corrupt_artifact"):
        await report(tmp_path / "home", folder.name)


async def test_all_pairs_cache_recovery_and_limits(tmp_path, lab):
    _, builds, sent, cleaned, violations = lab
    violations.update(["perturb_lock-17-1-parallel", "perturb_lock-17-2-parallel"])
    folder, data = await launch(tmp_path / "home", lab, (17, 41, 83))
    assert data["recomputed"] == "candidate", data["findings"][0]["gaps"]
    (job,) = data["experiments"]
    assert len(builds) == 4 and len(set(sent)) == 32 and sent == cleaned
    assert sum(t["build"]["cached"] for t in job["trials"]) == 28
    assert len(job["pairs"]) == 16 and not job["skipped"]
    for p in job["pairs"]:
        assert p["overlap"] and p["executed"] == 2
        assert p["perturbations"] == (16 if p["cct_seed"] else 0)
    plan = schedule.load(folder, job["contract_hash"])
    path = folder / "jobs" / job["job_id"]

    def recover():
        return runner.experiment(folder, path, plan, plan.sha, lambda node: None, lambda: False)

    assert recover().outcome == "violated"
    first = path / (job["trials"][0]["slot_id"] + ".json")
    changed = json.loads(first.read_bytes())
    changed["overlap"] = True
    first.write_text(json.dumps(changed))
    assert recover().reason == "assertion_mismatch"
    changed["scope"] = "other"
    first.write_text(json.dumps(changed))
    assert recover().reason == "invalid_trial_receipt"
    first.unlink()
    unknown = recover()
    assert unknown.outcome == "unknown" and unknown.nodes[-1] == "E14"
    assert len(sent) == len(cleaned) == 32 and len(builds) == 4


@pytest.mark.parametrize(
    "case,verdict",
    [
        ("baseline", "inconclusive"),
        ("clean", "not_reproduced"),
        ("client_only", "candidate"),
        ("dirty", "inconclusive"),
        ("deadline", "inconclusive"),
        ("cancelled", "inconclusive"),
    ],
)
async def test_plain_controls_and_interruption(tmp_path, lab, monkeypatch, case, verdict):
    _, _, sent, cleaned, _ = lab

    def drive(folder, stage, bundle, plan, slot, attempt, phase):
        sent.append(attempt)
        if case in {"deadline", "cancelled"}:
            raise RunError(case)
        parallel = slot["mode"] == "parallel"
        locks = 2 if case == "baseline" or (parallel and case == "client_only") else 1
        raw = observation(folder, slot, attempt, locks)
        if case == "dirty":
            raw["initial"] = "1 1 1"
        if parallel and case == "client_only":
            raw["intervals"] = observation(folder, dict(slot, width=1), attempt, locks)["intervals"]
        return raw

    monkeypatch.setattr(runner, "drive", drive)
    _, data = await launch(tmp_path / "home", lab)
    (job,) = data["experiments"]
    assert job["nodes"][-1] == "E14" and sent == cleaned
    assert data["recomputed"] == verdict
    if case in {"clean", "client_only"}:
        assert len(sent) == 4 and not job["skipped"]
    else:
        assert len(sent) == 1
        assert job["reason"] == {"dirty": "invalid_observation", "baseline": "failed_control"}.get(
            case, case
        )


def test_package_must_match_action_even_when_site_id_matches(tmp_path, lab):
    root = lab[0]
    site = "a" * 64
    (root / source.LOCK).write_text(f'CA_PROBE.hit("{site}:MARK");')
    package(root, tmp_path)
    bundle = maven.Bundle(key="key", sha=digest((tmp_path / "app.jar").read_bytes()))
    p = dict(path=source.LOCK, site_id=site, action="MARK")
    runner.verify(tmp_path, [p], bundle)
    for points in ([], [dict(p, action="MARK_CCT")], [dict(p, site_id="b" * 64)]):
        with pytest.raises(RunError, match="jar_probe_mismatch"):
            runner.verify(tmp_path, points, bundle)


def test_server_seed_and_complete_hits_required():
    attempt = "a" * 32
    slot = dict(mode="parallel", width=8, driver_seed=None, cct_seed=17, instrumentation_ref=None)
    raw = observation(None, slot, attempt, 2)
    intervals = raw["intervals"]
    with pytest.raises(RunError, match="incomplete_intervals"):
        observe.intervals(slot, attempt, "lock", raw["driver"], intervals[:-1])
    with pytest.raises(RunError, match="server_mismatch"):
        observe.intervals(
            slot, attempt, "lock", raw["driver"], [r.replace(" 17 /", " - /") for r in intervals]
        )
    point = dict(site_id="entry", action="MARK_CCT", purpose="entry")
    hits = [f"CA_HIT {attempt} entry 1 {i} 17 yield 100 0 100 false" for i in range(1, 17)]
    with pytest.raises(RunError, match="missing_hits"):
        observe.probes(slot, attempt, [point], hits[:-1])
    with pytest.raises(RunError, match="invalid_decision"):
        observe.probes(slot, attempt, [point], [s.replace("yield", "skipped_budget") for s in hits])


def test_approved_matrix_drift_stops_before_queue(tmp_path, lab, monkeypatch, capsys):
    root, builds, sent, _, _ = lab
    home = tmp_path / "home"

    def invoke(*args):
        monkeypatch.setattr(sys, "argv", ["concuragent", *args, "--state-dir", str(home), "--json"])
        main()
        return json.loads(capsys.readouterr().out)

    pending = invoke(
        "business",
        "--demo",
        "--root",
        str(root),
        "--matrix",
        "lock",
        "--cct-seed",
        "17",
        "--driver-seed",
        "41",
        "--allow-test",
    )
    ticket = pending["approval"]
    assert ticket["matrix"]["seeds"] == [17] and ticket["matrix"]["driver_seed"] == 41
    assert ticket["matrix"]["requests"] == 128
    key = pending["run_id"]
    matrix = session.run_folder(home, key) / "study/trial-matrix.jsonl"
    matrix.write_bytes(matrix.read_bytes().replace(b'"width":8', b'"width":1'))
    stopped = invoke("approve", key, ticket["action_hash"])
    assert stopped["error"] == "study_drift" and "jobs" not in stopped
    assert not sent and not builds


def test_driver_and_service_seeds_are_separate(market, monkeypatch):
    folder, snapshot = market
    attempt = "a" * 32
    study = put(folder / "objects", catalog.encode(catalog.index(folder, folder.name, snapshot)))
    env = contract.Business(image="builder", runtime="runtime", driver_hash="driver")
    plan = schedule.freeze(folder, study, env, "lock", (17,), 1, 41)
    slot = schedule.matrix(plan, folder)[-1]
    jar = folder / "app.jar"
    jar.write_bytes(b"fixture")
    bundle = maven.Bundle(key="key", sha=digest(jar.read_bytes()))
    raw = observation(folder, slot, attempt, 1)
    calls = []

    def command(args, *rest):
        calls.append(args)
        if args[1] == "inspect":
            return b"true"
        if args[1] == "logs":
            return "\n".join([trial.READY, *raw["intervals"], *raw["hits"]]).encode()
        if args[1] == "exec":
            return raw["driver"].replace("8 - lock", "8 41 lock").encode()
        assert args[1] == "run"
        return b""

    monkeypatch.setattr(runner, "command", command)
    monkeypatch.setattr(trial, "command", command)
    monkeypatch.setattr(fixtures, "allocate", lambda *_: folder / "synthetic.env")
    monkeypatch.setattr(fixtures, "initialize", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        fixtures, "query", lambda scope, sql: "0 0 0" if sql == fixtures.OBSERVE else "1 1 1"
    )
    monkeypatch.setattr(fixtures, "reservation", lambda scope: ("0", "leader"))
    monkeypatch.setattr(fixtures, "replica", lambda: "caught_up")
    monkeypatch.setattr(runner.lab, "redis", lambda *_: '"ok"')
    args = (folder, folder, bundle, plan, slot, attempt, lambda n: None)
    result = runner.drive(*args)
    assert "CCT_SEED=17" in calls[0] and f"CA_ATTEMPT={attempt}" in calls[0]
    assert [a[-4:] for a in calls if a[1] == "exec"] == [["parallel", "41", "lock", attempt]]
    assert observe.intervals(slot, attempt, "lock", result["driver"], result["intervals"])[1]
    calls.clear()
    monkeypatch.setattr(fixtures, "initialize", lambda *args, **kwargs: jar.write_bytes(b"other"))
    with pytest.raises(RunError, match="jar_changed"):
        runner.drive(*args)
    assert not calls
