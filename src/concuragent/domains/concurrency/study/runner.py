"""单个 JobStore 任务内按冻结的槽位依次取证；未知动作仅对账。"""

import json
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from io import BytesIO
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from concuragent.contracts.run import RunError
from concuragent.infra import lab
from concuragent.memory.experience import ProfileMemory
from concuragent.storage.artifacts import digest, get, publish, put
from concuragent.storage.lock import writer

from ..backend import checkpoint, command
from ..business import contract, fixtures, maven, oracle, trial
from ..jvm import capture, tools
from . import audit, observe, schedule, settlement, transform
from .catalog import Json, encode
from .observe import Result, Sample, owner

OBSERVE = """SELECT COUNT(*),COUNT(DISTINCT g.team_id),COALESCE(SUM(g.lock_count),0)
FROM group_buy_order_list l JOIN group_buy_order g ON g.team_id=l.team_id
WHERE l.user_id='cf-user' AND l.out_trade_no='CF0000000001' AND l.status=0 AND g.activity_id=100123;"""


def verify(stage: Path, points: list[Json], bundle: maven.Bundle) -> None:
    jar = stage / "app.jar"
    if digest(jar.read_bytes()) != bundle.sha:
        raise RunError("jar_changed")
    with ZipFile(jar) as app:
        magic = bytes.fromhex("cafebabe")
        if not maven._member(app, "BOOT-INF/classes/cn/bugstack/Intervals.class").startswith(magic):
            raise RunError("invalid_jar")
        for _, path, _ in maven.TARGETS:
            module, rel = path.split("/src/main/java/")
            (nested,) = [
                n
                for n in app.namelist()
                if n.startswith("BOOT-INF/lib/" + module + "-") and n.endswith(".jar")
            ]
            with ZipFile(BytesIO(maven._member(app, nested, 16 * 1024**2))) as dep:
                code = maven._member(dep, rel[:-5] + ".class")
                expected = [p for p in points if p["path"] == path]
                tokens = {f'{p["site_id"]}:{p["action"]}'.encode() for p in expected}
                actual = set(re.findall(rb"[a-f0-9]{64}:MARK(?:_CCT)?", code))
                if bool(expected) != (b"CA_PROBE" in code) or tokens != actual:
                    raise RunError("jar_probe_mismatch")
                if expected and not maven._member(
                    dep, rel.rsplit("/", 1)[0] + "/CA_PROBE.class"
                ).startswith(magic):
                    raise RunError("invalid_jar")


def drive(
    folder: Path,
    stage: Path,
    bundle: maven.Bundle,
    plan: schedule.Plan,
    slot: Json,
    attempt: str,
    phase: Callable[[str], None],
) -> Json:
    run = plan.run_id
    scope = fixtures.scope(run, attempt)
    env = fixtures.allocate(run, attempt)
    fixtures.initialize(folder / "work", scope, dirty=plan.environment.case == "dirty")
    phase("startup")
    if digest((stage / "app.jar").read_bytes()) != bundle.sha:
        raise RunError("jar_changed")
    trace = None
    if slot["collect_jvm"] and plan.capture:
        trace = tools.install(
            stage,
            plan.capture,
            attempt,
            "cn/bugstack/trigger/http/MarketTradeController",
            "service",
        )
    trial.launch(
        plan.environment.runtime,
        stage,
        env,
        attempt,
        matrix=True,
        seed=slot["cct_seed"],
        trace=trace,
    )
    trial.ready(stage, attempt, lambda: phase(""))
    if lab.redis("GET", scope + ":ready") != '"ok"':
        raise RunError("redis_binding_missing")
    initial = fixtures.query(scope, fixtures.OBSERVE)
    if oracle.state(initial) != oracle.EMPTY:
        raise RunError("dirty_initial_state")
    head = [
        "docker",
        "exec",
        f"ca-app-{attempt}",
        "java",
        "-Xmx128m",
        "-Dloader.main=cn.bugstack.Drive",
        "-cp",
        "/tmp/app.jar",
        "org.springframework.boot.loader.PropertiesLauncher",
    ]
    extra: Json = {}
    if plan.target == "settlement":
        phase("setup")
        extra["setup"] = command([*head, "prepare"], stage, 60).decode().strip()
        if extra["setup"].split()[1:] != ["200", "0000"]:
            raise RunError("invalid_setup")
        extra["pending"] = fixtures.query(scope, settlement.STATE)
        extra["paid_at"] = settlement.initial(extra["pending"])
        extra["reservation"] = fixtures.reservation(scope)
    phase("E10")
    begin = time.monotonic()
    driver = (
        command(
            [
                *head,
                slot["mode"],
                observe.seed(slot["driver_seed"]),
                plan.target,
                attempt,
                *([str(extra["paid_at"])] if extra else []),
            ],
            stage,
            90,
        )
        .decode()
        .strip()
    )
    elapsed = int((time.monotonic() - begin) * 1000)
    phase("E11")
    log = trial.logs(stage, attempt)
    intervals = [r for r in log.splitlines() if r.startswith("CA_INTERVAL ")]
    if plan.target == "settlement":
        stock, reservation = extra.pop("reservation")
        extra["setup_interval"] = intervals.pop(0)
        extra["settled"] = fixtures.query(scope, settlement.STATE)
        final = fixtures.query(scope, OBSERVE.replace("l.status=0", "l.status=1"))
    else:
        stock, reservation = fixtures.reservation(scope)
        final = fixtures.query(scope, OBSERVE)
    raw = dict(
        **extra,
        initial=initial,
        driver=driver,
        elapsed_ms=elapsed,
        intervals=intervals,
        hits=[r for r in log.splitlines() if r.startswith("CA_HIT ")],
        final=final,
        stock=stock,
        reservation=reservation,
        replica=fixtures.replica(),
        ready=trial.READY in log.splitlines(),
        diagnostic=trial.diagnose(log),
    )
    if trace:
        phase("E13")
        try:
            command(["docker", "stop", "--time", "12", f"ca-app-{attempt}"], stage, 20)
            raw["trace"] = capture.seal(trace, folder / "objects")
        except (RunError, OSError, UnicodeError) as exc:
            if str(exc) in {"cancelled", "deadline", "stale_lease"}:
                raise
            raw["trace"] = {}
    return raw


def confirmed(trials: list[Sample], plan: schedule.Plan) -> bool:
    hits = [t for t in trials if t.verdict == "violated" and t.overlap]
    return (
        len(hits) >= 2
        and plan.driver_seed is None
        and any(t.slot_id.startswith("plain-") and not t.slot_id.endswith("-jvm") for t in hits)
    )


def experiment(
    folder: Path,
    job: Path,
    plan: schedule.Plan,
    sha: str,
    emit: Callable[[str], None],
    cancel: Callable[[], bool],
) -> Result:
    run = folder.name
    cache = ProfileMemory(job.parent / "business-cache")
    obj = folder / "objects"
    env = plan.environment
    rows = schedule.matrix(plan)
    result = Result(
        job_id=job.name,
        snapshot=plan.snapshot,
        contract_hash=sha,
        scenario=plan,
        trials=[],
        nodes=[],
        skipped=[r["slot_id"] for r in rows],
    )
    clean = True
    spans: dict[str, int] = {}
    last = ""
    start = time.monotonic()

    def phase(node: str = "") -> None:
        nonlocal last, start
        if node:
            if last:
                spans[last] = int((time.monotonic() - start) * 1000)
            last, start = node, time.monotonic()
            emit(node)
            result.nodes.append(node)
        if cancel():
            raise RunError("cancelled")

    def cleanup(path: Path, attempt: str) -> None:
        nonlocal clean
        clean = False
        if path.read_text("ascii") != attempt:
            raise RunError("invalid_owner")
        trial.cleanup(run, job, attempt)
        publish(path.with_suffix(".done"), attempt.encode())
        clean = True

    def execute(slot: Json, tmp: Path) -> Sample:
        nonlocal last
        key = slot["slot_id"]
        variant = slot["variant"]
        attempt = owner(run, job.name, key)
        marker = job / (key + ".started")
        saved = marker.with_suffix(".json")
        if marker.exists():
            if (
                not saved.exists()
                or marker.read_text("ascii") != attempt
                or marker.with_suffix(".done").read_text("ascii") != attempt
            ):
                raise RunError("unknown_attempt")
            prev = Sample.model_validate_json(saved.read_bytes())
            audit.check_sample(obj, job.name, plan, slot, prev)
            return prev
        if saved.exists() or marker.with_suffix(".done").exists():
            raise RunError("unknown_attempt")
        spans.clear()
        last = ""
        phase("E07")
        root = tmp / variant
        if variant not in transforms:
            applied = transform.apply(folder, sha, variant, root)
            transforms[variant] = transform.archive(folder, job / variant, applied)
            maven.overlay(root)
            for name in ("Drive.java", "Intervals.java"):
                shutil.copyfile(schedule.ASSETS / name, root / maven.BOOT / name)
        phase("E08")
        stage = tmp / key
        publish(marker, attempt.encode())
        try:
            bundle = maven.build(env.image, root, stage, attempt, cache, plan.templates)
            points = (
                [json.loads(line) for line in get(obj, slot["instrumentation_ref"]).splitlines()]
                if slot["instrumentation_ref"]
                else []
            )
            verify(stage, points, bundle)
            phase("fixture")
            raw = drive(folder, stage, bundle, plan, slot, attempt, phase)
            raw.update(
                attempt_id=attempt,
                slot_id=key,
                plan_hash=sha,
                jar_hash=bundle.sha,
                scope=fixtures.scope(run, attempt),
                build_key=bundle.key,
                transform_ref=transforms[variant],
            )
            raw_ref = put(obj, encode(raw))
            publish(job / key / "observation.json", encode(raw).encode())
            phase("E12")
            facts = observe.derive(obj, plan, slot, attempt, raw, True)
            for name, k in (
                ("probe-hits.json", "hits_ref"),
                ("cct-decisions.jsonl", "decisions_ref"),
            ):
                publish(job / key / name, get(obj, facts[k]).encode())
            phase("cleanup")
        finally:
            token = checkpoint.set(None)
            try:
                cleanup(marker, attempt)
            finally:
                checkpoint.reset(token)
        spans["cleanup"] = int((time.monotonic() - start) * 1000)
        sample = Sample(
            attempt_id=attempt,
            slot_id=key,
            scope=fixtures.scope(run, attempt),
            contract_hash=sha,
            build=bundle,
            transform_ref=transforms[variant],
            raw_ref=raw_ref,
            elapsed_ms=spans,
            **facts,
        )
        publish(saved, sample.model_dump_json().encode())
        return sample

    transforms: dict[str, str] = {}
    try:
        with writer(job):
            for slot in rows:
                key = slot["slot_id"]
                pending = job / (key + ".started")
                if pending.exists() and not pending.with_suffix(".done").exists():
                    cleanup(pending, owner(run, job.name, key))
            phase("E01")
            if plan != schedule.load(folder, sha) or env != contract.plan(env.case):
                raise RunError("profile_or_snapshot_changed")
            rows = schedule.matrix(plan, folder)
            phase("E02")
            if plan.target == "settlement":
                settlement.contract(folder / "work")
            lab.check()
            fixtures.fixture(folder / "work")
            with tempfile.TemporaryDirectory(prefix="p5-") as tmp:
                for slot in rows:
                    phase()
                    token = checkpoint.set(phase)
                    try:
                        sample = execute(slot, Path(tmp))
                    finally:
                        checkpoint.reset(token)
                    result.trials.append(sample)
                    result.skipped.pop(0)
                    if slot["mode"] == "serial" and sample.verdict != "passed":
                        raise RunError("failed_control")
                    if confirmed(result.trials, plan):
                        break
            outcome = (
                "violated" if any(t.verdict == "violated" for t in result.trials) else "passed"
            )
            return result.model_copy(update=dict(outcome=outcome, cleanup=clean))
    except (
        RunError,
        OSError,
        ValueError,
        KeyError,
        IndexError,
        RuntimeError,
        subprocess.TimeoutExpired,
        BadZipFile,
    ) as exc:
        reason = str(exc) if isinstance(exc, RunError) else type(exc).__name__
        if reason == "run_busy":
            raise
        publish(
            job / "rejection.json",
            encode(dict(plan_hash=sha, reason=reason, slot=result.skipped[:1])).encode(),
        )
        return result.model_copy(
            update=dict(
                reason=reason if clean else "cleanup_failed",
                cleanup=clean,
                outcome={
                    "unknown_attempt": "unknown",
                    "cancelled": "cancelled",
                    "deadline": "timeout",
                    "process_limit": "timeout",
                }.get(reason, "invalid"),
            )
        )
    finally:
        emit("E14")
        result.nodes.append("E14")
