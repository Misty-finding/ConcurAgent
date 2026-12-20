"""终态任务的保留期回收。先标记有效回执、历史报告和可恢复工件，再回收无引用对象。"""

import asyncio
import json
import re
import time
from pathlib import Path

from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import digest
from concuragent.storage.db import database
from concuragent.storage.lock import writer

KEY = re.compile(r"[a-f0-9]{64}")
# 终态 Run 不再推进。worker 的独立提交、父任务未消费的唤醒、用量未决均须排除。
ELIGIBLE = """
    SELECT id,frame FROM runs r
    WHERE status IN ('completed','cancelled','failed','partial')
    AND NOT EXISTS (SELECT 1 FROM jobs WHERE run_id=r.id AND state!='done')
    AND NOT EXISTS (SELECT 1 FROM wakeups WHERE run_id=r.id AND consumed=0)
    AND NOT EXISTS (SELECT 1 FROM requests WHERE run_id=r.id AND charged IS NULL)
    AND NOT EXISTS (SELECT 1 FROM approvals WHERE run_id=r.id AND decision='pending')
    AND NOT EXISTS (SELECT 1 FROM model_calls WHERE run_id=r.id
                    AND state NOT IN ('settled','released'))
"""
# 工具回执、原始实验结果和模型输入包不一定登记在 artifacts 表中。
REFERENCES = """
    SELECT frame FROM runs WHERE id=:run
    UNION ALL SELECT plan FROM runs WHERE id=:run
    UNION ALL SELECT digest FROM artifacts WHERE run_id=:run
    UNION ALL SELECT receipt FROM calls WHERE run_id=:run
    UNION ALL SELECT request_hash FROM model_calls WHERE run_id=:run
    UNION ALL SELECT reply FROM model_calls WHERE run_id=:run
    UNION ALL SELECT response FROM requests WHERE run_id=:run
    UNION ALL SELECT detail FROM events WHERE run_id=:run
    UNION ALL SELECT result_ref FROM jobs WHERE run_id=:run
    UNION ALL SELECT profile FROM experiments e JOIN jobs j ON j.id=e.job_id WHERE j.run_id=:run
"""


def _linked(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def prune(cache: Path, cutoff: float) -> int:
    if _linked(cache) or not cache.is_dir():
        return 0
    keep: set[str] = set()
    expired = []
    for item in cache.glob("*.json"):
        if _linked(item) or not item.is_file() or not KEY.fullmatch(item.stem):
            continue
        if item.stat().st_mtime < cutoff:
            expired.append(item)
        else:
            try:
                sha = json.loads(item.read_bytes())["sha"]
                if not KEY.fullmatch(sha):
                    return 0
                keep.add(sha)
            except (KeyError, TypeError, ValueError):
                return 0
    for jar in cache.glob("*.jar"):
        if (
            not _linked(jar)
            and jar.is_file()
            and KEY.fullmatch(jar.stem)
            and jar.stem not in keep
            and jar.stat().st_mtime < cutoff
        ):
            expired.append(jar)
    for path in expired:
        path.unlink()
    return len(expired)


def _settled(marker: Path, run: Path) -> bool:
    receipt = marker.with_suffix(".json")
    done = marker.with_suffix(".done")
    if _linked(receipt) or _linked(done):
        return False
    if marker.parent == run:
        # 普通测试只发布回执；缺失或截断意味着执行效果未知。
        return receipt.is_file() and isinstance(json.loads(receipt.read_bytes()), dict)
    attempt = marker.read_text("ascii")
    if marker.stem == "intake-pair":
        if not receipt.is_file():
            return False
        pair = json.loads(receipt.read_bytes())
        if not isinstance(pair, dict):
            return False
        profile, receipts, engine = pair.get("job"), pair.get("receipts"), pair.get("engine")
        return (
            isinstance(profile, dict)
            and profile.get("plan_ref") == attempt
            and isinstance(receipts, list)
            and len(receipts) == 2
            and all(isinstance(r, dict) and r.get("cleanup") == "done" for r in receipts)
            and (engine is None or isinstance(engine, dict) and engine.get("cleanup") == "done")
        )
    if marker.stem in {"serial", "parallel", "threads"} or marker.stem.startswith(
        ("plain-", "observation-", "perturb_lock-", "perturb_entry-")
    ):
        # P4：发布了 HTTP 观测仍可能处于资源回收中。
        if not done.is_file() or done.read_text("ascii") != attempt:
            return False
        if marker.stem == "threads":
            return receipt.is_file() and bool(KEY.fullmatch(receipt.read_text("ascii")))
    elif done.is_file():
        return done.read_text("ascii") == attempt
    # P3：每轮只有 started 与 JSON，必须属于同一尝试。
    if not receipt.is_file():
        return False
    data = json.loads(receipt.read_bytes())
    return isinstance(data, dict) and data.get("attempt_id") == attempt


def _records(folder: Path, run: Path, keep: set[str]) -> bool:
    for item in folder.iterdir():
        if _linked(item) or item.suffix == ".pending":
            return False
        if item.suffix == ".started" and not _settled(item, run):
            return False
        if item.suffix in {".json", ".md"} and item.is_file():
            keep.update(KEY.findall(item.read_text("utf8")))
    return True


def _sweep(run: Path, keep: set[str], cutoff: float) -> int:
    run = run.absolute()
    jobs, objects = run / "jobs", run / "objects"
    if not run.is_dir() or run.resolve() != run or _linked(run / "writer.lock"):
        return 0
    with writer(run):
        if not _records(run, run, keep):
            return 0
        reports = run / "reports"
        if reports.is_dir() and not _records(reports, run, keep):
            return 0
        if jobs.is_dir():
            for child in jobs.iterdir():
                if _linked(child) or (child.is_dir() and not _records(child, run, keep)):
                    return 0
        # 先完整标记，再执行删除。未到期对象可能是另一组较早工件的唯一索引。
        edges: dict[str, set[str]] = {}
        if objects.is_dir():
            for item in objects.iterdir():
                if not KEY.fullmatch(item.name) or _linked(item) or not item.is_file():
                    continue
                if item.stat().st_size > 8 * 1024**2:
                    return 0
                raw = item.read_bytes()
                if digest(raw) != item.name:
                    return 0
                edges[item.name] = set(KEY.findall(raw.decode()))
                if item.stat().st_mtime >= cutoff:
                    keep.add(item.name)
        pending = list(keep)
        while pending:
            pending.extend(edges.pop(pending.pop(), set()))
        for key in edges:
            (objects / key).unlink()
        return len(edges) + prune(jobs / "business-cache", cutoff)


async def collect_orphans(home: Path, days: int = 14) -> int:
    if days < 1:
        raise ValueError("retention")
    cutoff = time.time() - days * 86400
    removed = 0
    async with database(home) as db:
        for row in await db.execute_fetchall(ELIGIBLE):
            key = row["id"]
            if not re.fullmatch("[a-f0-9]{32}", key):
                continue
            try:
                frame = json.loads(row["frame"])
                if not isinstance(frame, dict) or frame.get("error") in (
                    "unknown_edit_effect",
                    "unknown_test_effect",
                    "usage_unknown",
                ):
                    continue
                rows = await db.execute_fetchall(REFERENCES, {"run": key})
                keep = {ref for record in rows if record[0] for ref in KEY.findall(record[0])}
                removed += await asyncio.to_thread(_sweep, home / "runs" / key, keep, cutoff)
            except (UnicodeError, json.JSONDecodeError):
                # 不可读的本地回执可能含有尚未标记的证据。
                continue
            except RunError as exc:
                if str(exc) != "run_busy":
                    raise
    return removed
