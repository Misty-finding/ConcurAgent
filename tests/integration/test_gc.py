"""用真实 WAL、回执和内容寻址目录验证回收边界。"""

import json
import os
from uuid import uuid4

import pytest

from concuragent.storage.artifacts import get, put
from concuragent.storage.db import database, transaction
from concuragent.storage.gc import collect_orphans
from concuragent.storage.jobs import JobStore
from concuragent.storage.journal import Journal
from concuragent.storage.lock import writer


def expired(objects, content):
    ref = put(objects, content)
    os.utime(objects / ref, (1, 1))
    return ref


@pytest.fixture
async def archive(tmp_path):
    key = uuid4().hex
    run = tmp_path / "runs" / key
    run.mkdir(parents=True)
    async with database(tmp_path) as db:
        await Journal(db, key).create(tmp_path, "{}", "{}", 100, 10)
        await db.execute("UPDATE runs SET status='completed'")
        yield run, db


async def test_reclaim_only_unreachable_objects(archive, tmp_path):
    run, db = archive
    objects = run / "objects"
    key = run.name
    refs = {
        name: expired(objects, name)
        for name in ["frame", "artifact", "packet", "call", "job", "test", "report", "indirect"]
    }
    await db.execute("UPDATE runs SET frame=?", (json.dumps({"pending": {"ref": refs["frame"]}}),))
    await db.execute("INSERT INTO artifacts VALUES(?,?,8)", (key, refs["artifact"]))
    await db.execute(
        "INSERT INTO model_calls(run_id,turn,request_id,role,request_hash,reserved,state)"
        " VALUES(?,1,'req','agent',?,10,'settled')",
        (key, refs["packet"]),
    )
    await db.execute(
        "INSERT INTO calls VALUES(?,1,'a',?)", (key, json.dumps({"ref": refs["call"]}))
    )
    store = JobStore(db)
    job = await store.submit(key, "1", "plan", "snapshot")
    await store.complete(await store.claim(job, "worker", 1, 90), 2, refs["job"])
    async with transaction(db):
        assert await store.consume(key, job)
    (run / "test-1.started").touch()
    (run / "test-1.json").write_text(json.dumps({"ref": refs["test"]}))
    reports = run / "reports"
    reports.mkdir()
    (reports / "check.md").write_text(expired(objects, "ref:" + refs["report"]))
    recent = put(objects, "ref:" + refs["indirect"])
    orphan = expired(objects, "unused")
    parent = expired(objects, "ref:" + orphan)
    assert await collect_orphans(tmp_path) == 2
    for original, ref in refs.items():
        assert get(objects, ref) == original
    assert (objects / recent).exists()
    assert not (objects / orphan).exists() and not (objects / parent).exists()
    assert await collect_orphans(tmp_path) == 0


async def test_unsettled_calls_jobs_wakeup_or_lock_keep_entire_run(archive, tmp_path):
    run, db = archive
    expired(run / "objects", "unpublished")
    await db.execute(
        "INSERT INTO model_calls(run_id,turn,request_id,role,request_hash,reserved,state)"
        " VALUES(?,1,'req','agent','hash',10,'unknown')",
        (run.name,),
    )
    assert await collect_orphans(tmp_path) == 0
    await db.execute("UPDATE model_calls SET state='settled'")
    store = JobStore(db)
    job = await store.submit(run.name, "2", "plan", "snapshot")
    lease = await store.claim(job, "worker", 1, 90)
    assert await collect_orphans(tmp_path) == 0
    await store.complete(lease, 2, put(run / "objects", "result"))
    assert await collect_orphans(tmp_path) == 0
    async with transaction(db):
        assert await store.consume(run.name, job)
    with writer(run):
        assert await collect_orphans(tmp_path) == 0
    assert await collect_orphans(tmp_path) == 1


async def test_cleanup_and_receipt_must_match_attempt(archive, tmp_path):
    run, _ = archive
    expired(run / "objects", "unpublished")
    job = run / "jobs" / uuid4().hex
    job.mkdir(parents=True)
    (job / "serial.started").write_text("owner")
    (job / "serial.json").write_text('{"attempt_id":"owner"}')
    assert await collect_orphans(tmp_path) == 0
    (job / "serial.done").write_text("owner")
    (job / "outer-17.started").write_text("p3")
    (job / "outer-17.json").write_text('{"attempt_id":"other"}')
    assert await collect_orphans(tmp_path) == 0
    (job / "outer-17.json").write_text('{"attempt_id":"p3"}')
    pending = job / "catalog.pending"
    pending.touch()
    assert await collect_orphans(tmp_path) == 0
    pending.unlink()
    assert await collect_orphans(tmp_path) == 1


async def test_unresolved_tool_effect_and_malformed_manifest_preserve_evidence(archive, tmp_path):
    run, db = archive
    cache = run / "jobs" / "business-cache"
    cache.mkdir(parents=True)
    jar = cache / ("b" * 64 + ".jar")
    jar.write_bytes(b"jar")
    os.utime(jar, (1, 1))
    expired(run / "objects", "pending")
    await db.execute(
        "UPDATE runs SET status='partial',frame=?", (json.dumps({"error": "unknown_edit_effect"}),)
    )
    assert await collect_orphans(tmp_path) == 0
    await db.execute("UPDATE runs SET frame='{}'")
    manifest = cache / ("c" * 64 + ".json")
    manifest.write_text("{}")
    assert await collect_orphans(tmp_path) == 1
    assert jar.is_file()
    manifest.write_text(json.dumps({"sha": "invalid"}))
    assert await collect_orphans(tmp_path) == 0


async def test_never_walk_a_linked_object_store(archive, tmp_path):
    run, _ = archive
    other = tmp_path / "other"
    ref = expired(other, "different run")
    link = run / "objects"
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(other), str(link))
    else:
        link.symlink_to(other, target_is_directory=True)
    assert await collect_orphans(tmp_path) == 0
    assert get(other, ref) == "different run"


async def test_corrupt_receipt_or_object_blocks_sweep(archive, tmp_path):
    run, _ = archive
    objects = run / "objects"
    expired(objects, "orphan")
    job = run / "jobs" / uuid4().hex
    job.mkdir(parents=True)
    (job / "plain-17.started").write_text("attempt")
    receipt = job / "plain-17.json"
    receipt.write_text("{")
    assert await collect_orphans(tmp_path) == 0
    receipt.write_text('{"attempt_id":"attempt"}')
    (objects / ("b" * 64)).write_text("wrong digest")
    assert await collect_orphans(tmp_path) == 0
