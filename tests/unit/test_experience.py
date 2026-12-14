import os
import sys

import pytest

from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.backend import checkpoint, command
from concuragent.memory.experience import ProfileMemory
from concuragent.storage.db import database
from concuragent.storage.gc import collect_orphans, prune
from concuragent.storage.journal import Journal


def test_reuse_only_intact_content(tmp_path):
    cache = ProfileMemory(tmp_path / "cache")
    jar = tmp_path / "app.jar"
    jar.write_bytes(b"built")
    key = "1" * 64
    target = tmp_path / "second.jar"
    sha = cache.remember(key, jar, "jdk", "app")
    assert cache.restore("2" * 64, target) is None
    assert cache.restore(key, target) == sha and target.read_bytes() == jar.read_bytes()
    blob = cache.root / (sha + ".jar")
    blob.write_bytes(b"corrupted")
    assert cache.restore(key, target) is None
    os.utime(blob, (1, 1))
    assert prune(cache.root, 2) == 0
    (cache.root / (key + ".json")).write_text("{}")
    assert cache.restore(key, target) is None


async def test_maintenance_retains_inflight_and_unreconciled(tmp_path):
    key = "1" * 32
    run = tmp_path / "runs" / key
    root = run / "jobs" / "business-cache"
    root.mkdir(parents=True)
    jar = run / "evidence"
    jar.write_bytes(b"evidence")
    ProfileMemory(root).remember("a" * 64, jar, "image", "module")
    for item in root.iterdir():
        os.utime(item, (1, 1))
    async with database(tmp_path) as db:
        await Journal(db, key).create(tmp_path, "{}", "{}", 0, 0)
        assert await collect_orphans(tmp_path) == 0
        await db.execute("UPDATE runs SET status='partial'")
    pending = root / "attempt.started"
    pending.touch()
    assert await collect_orphans(tmp_path) == 0
    pending.with_suffix(".done").touch()
    assert await collect_orphans(tmp_path) == 2
    assert jar.read_bytes() == b"evidence"
    with pytest.raises(ValueError):
        await collect_orphans(tmp_path, 0)


def test_cancel_interrupts_running_process(tmp_path):
    def cancel():
        raise RunError("cancelled")

    token = checkpoint.set(cancel)
    try:
        with pytest.raises(RunError, match="cancelled"):
            command([sys.executable, "-c", "import time; time.sleep(10)"], tmp_path)
    finally:
        checkpoint.reset(token)
