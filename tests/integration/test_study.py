import json
import shutil
import subprocess
import sys

import pytest

from concuragent.contracts.plan import Study
from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.business import source
from concuragent.domains.concurrency.business.contract import Business
from concuragent.domains.concurrency.study import catalog, schedule, transform
from concuragent.memory.facts import project_id, recall, remember
from concuragent.storage.artifacts import digest, get, put
from concuragent.storage.db import database
from concuragent.storage.jobs import JobStore
from concuragent.storage.journal import Journal
from concuragent.workspace.copy import materialize

RUN = "a" * 32


@pytest.fixture
def market(tmp_path):
    work = tmp_path / "work"
    for path, body in [
        (source.ENTRY, "if (k==null) return; service.lockMarketPayOrder(k);"),
        (source.LOCK, "repository.lockOutTradeNo(k); repository.lockMarketPayOrder(k);"),
        (source.REPO, "dao.updateAddLockCount(k);"),
    ]:
        p = work / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(
            (
                "class "
                + p.stem
                + " { Object dao; void lockMarketPayOrder(String k) { /* 🐚 */ "
                + body
                + " } }\r\n"
            ).encode()
        )
    xml = work / source.XML
    xml.parent.mkdir(parents=True)
    xml.write_text(
        '<mapper><update id="updateAddLockCount">update x set lock_count=1</update></mapper>'
    )
    return tmp_path, materialize(work)


def test_restart_semantics_and_scope(market):
    folder, snapshot = market
    manifest = catalog.index(folder, RUN, snapshot)
    assert manifest == catalog.index(folder, RUN, snapshot)
    page = catalog.lookup(folder, RUN, json.loads(json.dumps(manifest)), "site_id")
    sites = page["rows"]
    assert len(sites) == len(set(s["site_id"] for s in sites)) >= 6
    lock = next(s for s in sites if s["purpose"] == "lock")
    data = (folder / "work" / source.LOCK).read_bytes()
    assert data[lock["start"] : lock["end"]] == b"repository.lockOutTradeNo(k);"
    assert lock["range"][1] == data.decode().index("repository") + 1
    assert lock["source_sha256"] == digest(data)
    assert page["structure"]["edges"][-1]["to"] == "updateAddLockCount"
    assert catalog.lookup(folder, RUN, manifest, "site_id", 2)["rows"] == sites[1:]
    for forged in [dict(manifest, run_id="b" * 32), dict(manifest, snapshot="0" * 64)]:
        with pytest.raises(RunError):
            catalog.lookup(folder, RUN, forged, "")
    with pytest.raises(RunError):
        catalog.freeze(folder, "../bad", "x")
    (folder / "study/probe-catalog.jsonl").write_bytes(b"")
    with pytest.raises(RunError):
        catalog.lookup(folder, RUN, manifest, "")


def test_overloaded_or_stale(market):
    folder, snapshot = market
    p = folder / "work" / source.LOCK
    p.write_bytes(p.read_bytes().rstrip()[:-1] + b"void lockMarketPayOrder() {} }")
    with pytest.raises(RunError, match="stale_workspace"):
        catalog.index(folder, RUN, snapshot)
    with pytest.raises(RunError, match="ambiguous_entry"):
        catalog.index(folder, RUN, materialize(folder / "work"))


def test_scoped_queries(market):
    folder, snapshot = market
    manifest = catalog.index(folder, folder.name, snapshot)
    ref = put(folder / "objects", catalog.encode(manifest))
    for view in ("sites", "symbol", "mapper", "memory", "hypothesis", "synchronization"):
        page = json.loads(catalog.query(folder, ref, snapshot, Study(view=view)))
        assert page["total"] and len(page["rows"]) <= 5
    with pytest.raises(RunError, match="study_drift"):
        catalog.query(folder, ref, "x", Study(view="sites"))


async def test_conflicts_are_not_silently_replaced(tmp_path):
    (tmp_path / "x.py").write_text("x=3")
    async with database(tmp_path / "db") as db:
        for note in ("one", "other"):
            await remember(db, tmp_path, "x.py", note)
        assert not await recall(db, project_id(tmp_path), tmp_path)
        assert len(await db.execute_fetchall("select * from fact_versions")) == 2


def test_new_process_only_reads_approved_plan(market, monkeypatch):
    folder, snapshot = market
    producer = """
import sys
from pathlib import Path
from concuragent.domains.concurrency.business.contract import Business
from concuragent.domains.concurrency.study import catalog, schedule
from concuragent.storage.artifacts import put

folder = Path(sys.argv[1])
manifest = catalog.index(folder, folder.name, sys.argv[2])
study = put(folder / "objects", catalog.encode(manifest))
env = Business(image="build", runtime="app", driver_hash="driver")
print(schedule.freeze(folder, study, env, "lock", (17, 41, 83), 2, None).sha)
"""
    sha = subprocess.check_output(
        [sys.executable, "-I", "-c", producer, folder, snapshot], text=True
    ).strip()
    consumer = """
import sys
from pathlib import Path
from concuragent.domains.concurrency.study import transform

transform.apply(Path(sys.argv[1]), sys.argv[2], "perturb_lock", Path(sys.argv[3]))
"""
    stage = folder / "copy"
    subprocess.run([sys.executable, "-I", "-c", consumer, folder, sha, stage], check=True)
    plan = schedule.load(folder, sha)
    assert plan.sha == sha and plan.slots == 32 and len(plan.variants) == 3
    assert b"CA_PROBE" in (stage / source.LOCK).read_bytes()
    assert materialize(folder / "work") == snapshot
    with pytest.raises(RunError, match="unsafe_output"):
        transform.apply(folder, sha, "plain", folder / "work/output")
    with pytest.raises(RunError, match="invalid_variant"):
        transform.apply(folder, sha, "unknown", folder / "other")
    with monkeypatch.context() as changed:
        changed.setattr(schedule, "templates", lambda: "f" * 64)
        with pytest.raises(RunError, match="plan_drift"):
            schedule.load(folder, sha)
        assert schedule.archived(folder, sha) == plan
    rows = [json.loads(line) for line in get(folder / "objects", plan.matrix.sha).splitlines()]
    assert len({r["slot_id"] for r in rows}) == 32
    assert sum(r["requests"] for r in rows) == 512
    for a, b in zip(rows[::2], rows[1::2], strict=True):
        assert (a["mode"], a["width"], b["mode"], b["width"]) == ("serial", 1, "parallel", 8)
        assert a["pair_id"] == b["pair_id"] and a["instrumentation_ref"] == b["instrumentation_ref"]
    for name in ("trial-plan.json", "trial-matrix.jsonl", plan.variants["perturb_lock"].name):
        target = folder / "study" / name
        original = target.read_bytes()
        mutations = [original[:-1], original + b"\n"]
        if name.endswith(".jsonl"):
            mutations.append(b"".join(original.splitlines(keepends=True)[:-1]))
        if "variants" in name:
            mutations += [
                original.replace(b"MARK_CCT", b"OTHER"),
                original.replace(b'"range":[1,', b'"range":[2,'),
            ]
        for bad in mutations:
            assert bad != original
            target.write_bytes(bad)
            with pytest.raises(RunError, match="study_drift"):
                transform.apply(folder, sha, "plain", folder / "other")
            assert not (folder / "other").exists()
        target.write_bytes(original)
    other = folder / "foreign"
    for name in ("study", "objects", "work"):
        shutil.copytree(folder / name, other / name)
    with pytest.raises(RunError):
        schedule.load(other, sha)
    (folder / "work" / source.ENTRY).write_bytes(b"changed")
    with pytest.raises(RunError, match="stale_workspace"):
        schedule.load(folder, sha)
    with pytest.raises(RunError, match="stale_workspace"):
        transform.apply(folder, sha, "observation", folder / "other")
    assert not (folder / "other").exists()


def test_rehashed_catalog_cannot_change_approved_source(market):
    folder, snapshot = market
    manifest = catalog.index(folder, folder.name, snapshot)
    name = "probe-catalog.jsonl"
    rows = [json.loads(r) for r in (folder / "study" / name).read_bytes().splitlines()]
    next(r for r in rows if r["purpose"] == "entry")["range"][0] += 1
    manifest["refs"][name] = catalog.freeze(folder, name, catalog.lines(rows))
    study = put(folder / "objects", catalog.encode(manifest))
    env = Business(image="builder", runtime="runtime", driver_hash="driver")
    with pytest.raises(RunError, match="probe_drift"):
        schedule.freeze(folder, study, env, "lock", (17,), 1, None)
    assert not (folder / "study/trial-plan.json").exists()
    assert not (folder / "study/variants").exists()


def test_same_line_anchors_are_mapped_independently(market):
    folder, snapshot = market
    _, sites = catalog.analyze(folder / "work", snapshot)
    points = [
        dict(r, action="MARK") for r in sites if r["path"] == source.LOCK and r["side"] == "before"
    ]
    assert len(points) == 2 and points[0]["range"][0] == points[1]["range"][0]
    original = (folder / "work" / source.LOCK).read_bytes()
    patched, maps = transform.patch(original, list(reversed(points)))
    stage = folder / "copy"
    materialize(folder / "work", stage)
    (stage / source.LOCK).write_bytes(patched)
    parsed = catalog.parse(stage, [source.LOCK])
    for point, entry in zip(points, maps, strict=True):
        assert entry["original"] == point["range"]
        assert any(
            r["range"] == entry["mapped"] and r["anchor_sha256"] == point["anchor_sha256"]
            for r in parsed
        )
        assert (
            patched.splitlines()[entry["synthetic"] - 1].strip()
            == f'CA_PROBE.hit("{point["site_id"]}:MARK");'.encode()
        )
    with pytest.raises(RunError, match="probe_drift"):
        transform.patch(original, [points[0], dict(points[1], anchor_sha256="f" * 64)])
    assert materialize(folder / "work") == snapshot


def test_batch_never_publishes_if_second_helper_collides(market):
    folder, _ = market
    work = folder / "work"
    (work / source.ENTRY).with_name("CA_PROBE.java").write_text("class CA_PROBE {}")
    snapshot = materialize(work)
    study = put(folder / "objects", catalog.encode(catalog.index(folder, folder.name, snapshot)))
    env = Business(image="builder", runtime="runtime", driver_hash="driver")
    plan = schedule.freeze(folder, study, env, "lock", (17,), 1, None)
    with pytest.raises(RunError, match="probe_collision"):
        transform.apply(folder, plan.sha, "observation", folder / "stage")
    assert not (folder / "stage").exists()
    assert materialize(work) == snapshot and b"CA_PROBE" not in (work / source.LOCK).read_bytes()


async def test_reserved_slots_are_idempotent(tmp_path):
    async with database(tmp_path) as db:
        await Journal(db, RUN).create(tmp_path, "{}", "{}", 100, 1)
        store = JobStore(db)
        args = dict(
            run_id=RUN, plan_hash="a", snapshot="s", profile="p", kind="matrix", slots=("x", "y")
        )
        first = await store.submit(call_id="1", **args)
        assert first == await store.submit(call_id="2", **args)
        with pytest.raises(RunError):
            await store.submit(call_id="1", **dict(args, slots=("x", "z")))
        assert len(await db.execute_fetchall("SELECT * FROM job_slots")) == 2
