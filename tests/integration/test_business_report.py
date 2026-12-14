"""从归档的 SQLite 和不可变对象重算；没有源码、配置目录、Docker 或 API。"""

import json
from pathlib import Path
from uuid import uuid4

import pytest

from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.frame import Frame
from concuragent.contracts.plan import Experiment, Receipt
from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.business import fixtures, maven, oracle, source
from concuragent.domains.concurrency.business.contract import Business, Result, Sample
from concuragent.reports.experiment import markdown, report
from concuragent.reports.session import query
from concuragent.storage.artifacts import digest, put
from concuragent.storage.db import database
from concuragent.storage.jobs import JobStore
from concuragent.storage.journal import Journal

BEFORE, AFTER = "a" * 64, "b" * 64


def result(run, job, revision, spec, outcome):
    record = Result(
        job_id=job,
        scenario=spec,
        contract_hash=spec.fingerprint,
        snapshot=revision,
        cleanup=True,
        outcome=outcome,
        reason="cancelled" if outcome == "cancelled" else "",
        sql=source.Statement(text_hash="1" * 64, dynamic=False),
        nodes=["E01", "E14"],
    )
    if outcome == "cancelled":
        return record
    for mark, path in [("entry", source.ENTRY), ("lock", source.LOCK)]:
        record.probes.append(
            maven.Anchor(
                path=path,
                mark=mark,
                line=5,
                mapped_line=6,
                source_hash="f" * 64,
                calls=("lockOrder",),
                methods=(
                    maven.Method(
                        owner=Path(path).stem,
                        method="lockMarketPayOrder",
                        start=2,
                        end=10,
                        sites=("lockOrder@5",),
                        fields=("service@1",),
                    ),
                ),
            )
        )
    for mode in ("serial", "parallel"):
        attempt = uuid4().hex
        serial = mode == "serial"
        actual = oracle.State(
            orders=1, teams=1, locks=4 if outcome == "violated" and not serial else 1
        )
        record.trials.append(
            Sample(
                attempt_id=attempt,
                scope=fixtures.scope(run, attempt),
                build=maven.Bundle(
                    key=digest((mode + revision).encode()), sha=digest(attempt.encode())
                ),
                snapshot=revision,
                contract_hash=spec.fingerprint,
                data=oracle.Observation(
                    mode=mode,
                    responses=["200 0000"] * (2 if serial else 16),
                    marks=(
                        []
                        if serial
                        else [f"CA_MARK entry {i}" for i in range(16)] + ["CA_MARK lock 7"]
                    ),
                    elapsed_ms=320,
                    actual=actual,
                    replica="lag",
                    background_verified=True,
                    stock="0",
                    reservation="leader",
                ),
            )
        )
    return record


async def archive(home, case="injected", cancel=False):
    run = uuid4().hex
    objects = home / "runs" / run / "objects"
    plan = AgentSpec(
        model="business-demo",
        prompt="同键重试，检查重复占位。",
        goal="repair",
        endpoint="https://offline.invalid",
        business=case,
    )
    profile = Business(case=case, image="builder", runtime="jdk", driver_hash="d" * 64)
    injected = case == "injected"
    frame = Frame(origin=BEFORE, input_snapshot=AFTER if injected else BEFORE, snapshot=BEFORE)
    async with database(home) as db:
        await Journal(db, run).create(
            home, plan.model_dump_json(), frame.model_dump_json(), 1000, 8
        )
        await db.execute("INSERT INTO sessions(id,project) VALUES(?, 'project')", (run,))
        await db.execute(
            """INSERT INTO agent_runs(run_id,session_id,client_key,goal_hash,deadline)
            VALUES(?,?,?,'goal',0)""",
            (run, run, run),
        )
        store = JobStore(db)

        async def record(receipt, action=""):
            await db.execute(
                "INSERT INTO calls VALUES(?,?,?,?)",
                (run, receipt.turn, action, receipt.model_dump_json()),
            )
            frame.history.append(receipt)
            frame.snapshot = receipt.after

        async def trial(turn, outcome):
            rev = frame.snapshot
            job = frame.job_id = await store.submit(
                run,
                str(turn),
                profile.fingerprint,
                rev,
                profile=profile.model_dump_json(),
                kind="business",
            )
            lease = await store.claim(job, "worker", 1, 60)
            evidence = result(run, job, rev, profile, outcome)
            ref = put(objects, evidence.model_dump_json())
            await store.complete(lease, 2, ref)
            if cancel:
                return
            action = Experiment(hypothesis="锁内重试可能重复占位")
            await record(
                Receipt(
                    turn=turn,
                    tool="experiment",
                    before=rev,
                    after=rev,
                    job_id=job,
                    result_ref=ref,
                    ref=put(objects, outcome),
                    preview=outcome,
                    hypothesis=action.hypothesis,
                    suite=profile.fingerprint,
                    exit_code=int(outcome != "passed"),
                    tests_run=2,
                    passed=outcome == "passed",
                ),
                digest((rev + action.model_dump_json()).encode()),
            )

        if cancel:
            await trial(1, "cancelled")
        elif injected:
            await trial(1, "violated")
            await record(
                Receipt(
                    turn=2,
                    tool="edit",
                    path=source.REPO,
                    before=BEFORE,
                    after=AFTER,
                    ref=put(objects, "-extraLock();\n"),
                    preview="-extraLock();",
                )
            )
            await trial(3, "passed")
            frame.verification = "verified"
        else:
            await trial(1, "passed")
            frame.verification = "not_reproduced"
        await db.execute(
            "UPDATE runs SET frame=?,status=?,cursor='END' WHERE id=?",
            (frame.model_dump_json(), "cancelled" if cancel else "completed", run),
        )
    return run


async def test_offline_regression_report_and_corruption(tmp_path, monkeypatch):
    key = await archive(tmp_path)
    monkeypatch.chdir(tmp_path)
    data = await report(tmp_path, key)
    assert data["recomputed"] == "verified" and data["patch_source"] == "reference"
    assert data["task"]["input_snapshot"] == data["revision"] == AFTER
    before, after = data["experiments"]
    assert before["trials"][1]["threads"] == 16
    assert after["trials"][1]["verdict"] == "passed"
    text = markdown(data)
    for detail in (
        "离线参考逆向补丁",
        "锁内重试可能重复占位",
        "(1, 1, 4)",
        "200 0000 × 16",
        "lockOrder@5",
        "GTID 副本 lag",
        "reservation=leader",
        "-extraLock();",
    ):
        assert detail in text
    ref = before["result_ref"]
    raw = await query(tmp_path, key, "evidence", ref=ref)
    assert raw["turn"] == 1 and json.loads(raw["text"])["outcome"] == "violated"
    (tmp_path / "runs" / key / "objects" / ref).write_text("{}", encoding="utf8")
    with pytest.raises(RunError, match="corrupt_artifact"):
        await report(tmp_path, key)


async def test_uncollected_cancellation_is_scoped_and_never_passes(tmp_path):
    key = await archive(tmp_path, cancel=True)
    data = await report(tmp_path, key)
    assert not data["experiments"] and data["recomputed"] == "unverified"
    assert "不计入验收" in markdown(data)
    ref = data["uncollected"][0]["result_ref"]
    raw = await query(tmp_path, key, "evidence", ref=ref)
    assert raw["turn"] is None and json.loads(raw["text"])["outcome"] == "cancelled"
    normal = await archive(tmp_path, "original")
    with pytest.raises(RunError, match="unknown_receipt"):
        await query(tmp_path, normal, "evidence", ref=ref)
    assert (await report(tmp_path, normal))["recomputed"] == "not_reproduced"


@pytest.mark.parametrize(
    ("mutation", "error"),
    [
        ("state", "assertion_mismatch"),
        ("scope", "unbound_observation"),
        ("receipt", "experiment_mismatch"),
        ("hypothesis", "experiment_mismatch"),
        ("outcome", "assertion_mismatch"),
        ("snapshot", "experiment_mismatch"),
        ("version", "revision_mismatch"),
        ("previous_jar", "reused_trial"),
        ("previous_lease", "reused_trial"),
    ],
)
async def test_rehashing_forged_claims_cannot_authorize_a_pass(tmp_path, mutation, error):
    key = await archive(tmp_path, "injected" if mutation.startswith("previous_") else "original")
    data = await report(tmp_path, key)
    item = data["receipts"][-1]
    objects = tmp_path / "runs" / key / "objects"
    job = json.loads((objects / item["result_ref"]).read_bytes())
    if mutation == "state":
        job["trials"][1]["data"]["actual"]["locks"] = 2
    if mutation == "scope":
        job["trials"][0]["scope"] = "ca" + "0" * 24
    if mutation == "snapshot":
        job["snapshot"] = AFTER
    if mutation == "version":
        item["after"] = AFTER
    if mutation == "outcome":
        item["exit_code"] = 1
    if mutation == "receipt":
        item["suite"] = "0" * 64
    if mutation == "hypothesis":
        item["hypothesis"] = "改写历史假设"
    before = data["experiments"][0]["trials"][1]
    if mutation == "previous_jar":
        job["trials"][1]["build"]["sha"] = before["build"]["sha"]
    if mutation == "previous_lease":
        for field in ("attempt_id", "scope"):
            job["trials"][1][field] = before[field]
    ref = item["result_ref"] = put(objects, json.dumps(job))
    async with database(tmp_path) as db:
        await db.execute("UPDATE jobs SET result_ref=? WHERE id=?", (ref, item["job_id"]))
        await db.execute(
            "UPDATE calls SET receipt=? WHERE run_id=? AND turn=?",
            (json.dumps(item), key, item["turn"]),
        )
    with pytest.raises(RunError, match=error):
        await report(tmp_path, key)
