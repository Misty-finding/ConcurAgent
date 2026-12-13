"""计数器领域工具：模型仅提出假设，输入范围、批准和结论由程序控制。"""

import asyncio
import json
from pathlib import Path
from typing import Literal

from concuragent.contracts.frame import Frame
from concuragent.contracts.plan import Receipt
from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import digest, get, put
from concuragent.storage.jobs import JobStore
from concuragent.storage.journal import Change, Journal

from .build import profile
from .contracts import Evidence


async def submit(log: Journal, f: Frame, backend: Literal["docker", "local"]) -> None:
    spec = await asyncio.to_thread(profile, backend)
    plan = spec.model_dump_json()
    if f.experiment_plan and plan != f.experiment_plan:
        raise RunError("experiment_profile_changed")
    f.experiment_plan = plan
    f.job_id = await JobStore(log.db).submit(
        log.id, str(f.turn), digest(plan.encode()), f.snapshot, profile=plan
    )
    f.waiting = "job"
    f.resume_at = "T05"


async def collect(log: Journal, f: Frame, folder: Path) -> Change:
    job = await JobStore(log.db).inspect(log.id, f.job_id)
    if job["state"] != "done":
        raise RunError("job_not_finished")
    result_ref = str(job["result_ref"])
    raw = await asyncio.to_thread(get, folder / "objects", result_ref)
    evidence = Evidence.model_validate_json(raw)
    if (
        evidence.snapshot != f.snapshot
        or evidence.job_id != f.job_id
        or evidence.contract_hash != digest(f.experiment_plan.encode())
    ):
        raise RunError("experiment_mismatch")
    summary = json.dumps(
        {
            "outcome": evidence.outcome,
            "reason": evidence.reason,
            "requests": 24,
            "workers": 8,
            "observations": [[t.mode, t.seed, t.completed, t.actual] for t in evidence.trials],
        },
        separators=(",", ":"),
    )
    ref = await asyncio.to_thread(put, folder / "objects", summary)
    valid = evidence.cleanup and evidence.outcome in {"passed", "violated"}
    f.pending = Receipt(
        turn=f.turn,
        tool="experiment",
        before=f.snapshot,
        after=f.snapshot,
        ref=ref,
        preview=summary,
        job_id=f.job_id,
        result_ref=result_ref,
        passed=valid and evidence.outcome == "passed",
        suite=evidence.contract_hash,
        exit_code=int(evidence.outcome == "violated") if valid else 2,
        tests_run=len(evidence.trials),
    )
    f.waiting = ""
    f.resume_at = None
    return Change(turn=f.turn, wake_job=f.job_id)


def assess(f: Frame) -> str:
    results = [r for r in f.history if r.tool == "experiment"]
    if not results or results[-1].exit_code == 2:
        return "invalid_experiment"
    first, last = results[0], results[-1]
    if first.before != f.origin or first.exit_code != 1 or f.origin == f.snapshot:
        return "not_reproduced" if first.exit_code == 0 else "missing_failure_or_patch"
    if last.after != f.snapshot:
        return "retest"
    if (
        not last.passed
        or not first.suite
        or first.suite != last.suite
        or not first.tests_run == last.tests_run == 6
    ):
        return "counter_regression_failed"
    return "verified"
