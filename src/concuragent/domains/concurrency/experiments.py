"""由无模型 worker 调用的单入口实验。任何路径都保留执行状态与范围。"""

import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal
from uuid import uuid4

from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import digest, publish
from concuragent.workspace.copy import materialize

from .assertions import evaluate, qualify, schedule
from .backend import java
from .build import build, profile
from .contracts import Evidence, Scenario, Trial


def experiment(
    work: Path,
    job: Path,
    spec: Scenario,
    snapshot: str,
    contract_hash: str,
    emit: Callable[[str], None],
    cancel: Callable[[], bool],
) -> Evidence:
    """E01–E06、E09–E12、E14。每轮独立进程，启动前落盘，已有未知尝试不重发。"""
    trials: list[Trial] = []
    nodes: list[str] = []
    sha = reason = ""
    outcome: Literal["passed", "violated", "invalid", "unknown", "cancelled"] = "invalid"
    hit = False
    cleaned = False

    def enter(node: str) -> None:
        nodes.append(node)
        emit(node)
        if cancel():
            raise RunError("cancelled")

    try:
        enter("E01")
        if profile(spec.backend, spec.image) != spec or materialize(work) != snapshot:
            raise RunError("profile_or_snapshot_changed")
        enter("E02")
        if contract_hash != digest(spec.model_dump_json().encode()):
            raise RunError("contract_changed")
        enter("E03")
        with tempfile.TemporaryDirectory(dir=job) as tmp:
            stage = Path(tmp)
            enter("E04")
            sha, hit = build(spec, work, stage, job.parent / "build-cache")
            enter("E05")
            for mode, seed in schedule(spec):
                enter("E06" if mode == "serial" else "E09")
                marker = job / f"{mode}-{seed}.started"
                receipt = marker.with_suffix(".json")
                if digest((stage / "counter.jar").read_bytes()) != sha:
                    raise RunError("jar_changed")
                if receipt.exists():
                    trial = Trial.model_validate_json(receipt.read_bytes())
                    if not marker.is_file() or marker.read_text() != trial.attempt_id:
                        raise RunError("invalid_trial_receipt")
                else:
                    if marker.exists():
                        raise RunError("unknown_attempt")
                    attempt = uuid4().hex
                    enter("E10")
                    publish(marker, attempt.encode())
                    begin = time.monotonic()
                    raw = java(
                        stage,
                        spec.image,
                        attempt,
                        "java",
                        "-Xmx128m",
                        "-jar",
                        "counter.jar",
                        mode,
                        str(seed),
                    )
                    elapsed = int((time.monotonic() - begin) * 1000)
                    enter("E11")
                    trial = qualify(spec, raw, mode, seed, attempt, elapsed)
                    publish(receipt, trial.model_dump_json().encode())
                enter("E12")
                trials.append(trial)
                if trial.verdict == "invalid":
                    raise RunError("invalid_observation")
                if mode in {"serial", "outer"} and trial.verdict != "passed":
                    raise RunError("failed_control")
            outcome = evaluate(spec, trials)
    except RunError as exc:
        reason = str(exc)
        if reason == "unknown_attempt":
            outcome = "unknown"
        elif reason == "cancelled":
            outcome = "cancelled"
    except (OSError, ValueError):
        reason = "experiment_io"
    finally:
        nodes.append("E14")
        emit("E14")
        cleaned = not any(p.is_dir() for p in job.iterdir())
    return Evidence(
        job_id=job.name,
        snapshot=snapshot,
        scenario=spec,
        contract_hash=contract_hash,
        jar_hash=sha,
        cache_hit=hit,
        trials=trials,
        nodes=nodes,
        outcome=outcome,
        reason=reason,
        cleanup=cleaned,
    )
