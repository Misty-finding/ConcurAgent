"""只清理已结束任务中可重建的构建缓存；证据对象不在此回收域内。"""

import json
import re
import time
from pathlib import Path

from concuragent.storage.db import database
from concuragent.storage.lock import writer


def prune(cache: Path, cutoff: float) -> int:
    if not cache.is_dir() or cache.is_symlink() or cache.is_junction():
        return 0
    keep = set()
    removed = 0
    for item in cache.glob("*.json"):
        if item.is_symlink() or not re.fullmatch("[a-f0-9]{64}", item.stem):
            continue
        if item.stat().st_mtime < cutoff:
            item.unlink()
            removed += 1
        else:
            keep.add(json.loads(item.read_bytes())["sha"])
    for jar in cache.glob("*.jar"):
        if (
            not jar.is_symlink()
            and re.fullmatch("[a-f0-9]{64}", jar.stem)
            and jar.stem not in keep
            and jar.stat().st_mtime < cutoff
        ):
            jar.unlink()
            removed += 1
    return removed


async def collect_orphans(home: Path, days: int = 14) -> int:
    if days < 1:
        raise ValueError("retention")
    cutoff = time.time() - days * 86400
    async with database(home) as db:
        rows = await db.execute_fetchall("""SELECT id FROM runs r
            WHERE status IN ('completed','cancelled','failed','partial')
            AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.run_id=r.id AND j.state!='done')
            AND NOT EXISTS (SELECT 1 FROM model_calls c WHERE c.run_id=r.id
                            AND c.state NOT IN ('settled','released'))""")
    removed = 0
    for row in rows:
        if not re.fullmatch("[a-f0-9]{32}", row[0]):
            continue
        run = home / "runs" / row[0]
        if not run.is_dir() or run.resolve() != run or (run / "jobs").resolve() != run / "jobs":
            continue
        with writer(run):
            if all(p.with_suffix(".done").is_file() for p in (run / "jobs").glob("*/*.started")):
                removed += prune(run / "jobs" / "business-cache", cutoff)
    return removed
