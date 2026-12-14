"""每个阶段先持久声明归属。崩溃后只恢复完整收据，未决的请求绝不重发。"""

import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path
from zipfile import BadZipFile

from concuragent.contracts.run import RunError
from concuragent.infra import lab
from concuragent.memory.experience import ProfileMemory
from concuragent.storage.artifacts import digest, publish
from concuragent.storage.lock import writer
from concuragent.workspace.copy import materialize

from ..backend import checkpoint
from . import fixtures, maven, source, trial
from .contract import Business, Result, Sample, plan, qualify
from .oracle import Mode


def experiment(
    work: Path,
    job: Path,
    spec: Business,
    snapshot: str,
    contract_hash: str,
    emit: Callable[[str], None],
    cancel: Callable[[], bool],
) -> Result:
    run = job.parent.parent.name
    r = Result(job_id=job.name, snapshot=snapshot, scenario=spec, contract_hash=contract_hash)
    cache = ProfileMemory(job.parent / "business-cache")
    cleaned = True
    indexing = job / "catalog.pending"

    def phase(node: str = "") -> None:
        if node:
            emit(node)
            r.nodes.append(node)
        if cancel():
            raise RunError("cancelled")

    def owner(marker: Path) -> str:
        # 同一作业每个模式最多执行一次；不能拿其他作业的标记回收其容器。
        return digest(repr((run, job.name, marker.stem)).encode())[:32]

    def release(marker: Path) -> None:
        nonlocal cleaned
        cleaned = False
        attempt = marker.read_text("ascii")
        if attempt != owner(marker):
            raise RunError("invalid_owner")
        trial.cleanup(run, job, attempt)
        if marker.with_suffix(".json").is_file():
            publish(marker.with_suffix(".done"), attempt.encode())
        cleaned = True

    def reap_index() -> None:
        nonlocal cleaned
        cleaned = False
        maven.reap(job, job.name)
        indexing.unlink()
        cleaned = True

    def execute(mode: Mode, root: Path) -> Sample:
        marker = job / (mode + ".started")
        receipt = marker.with_suffix(".json")
        done = marker.with_suffix(".done")
        if marker.is_file():
            if not receipt.is_file():
                raise RunError("unknown_attempt")
            attempt = marker.read_text("ascii")
            saved = Sample.model_validate_json(receipt.read_bytes())
            if (
                saved.attempt_id,
                saved.scope,
                saved.snapshot,
                saved.contract_hash,
                saved.data.mode,
                done.read_text("ascii"),
            ) != (attempt, fixtures.scope(run, attempt), snapshot, contract_hash, mode, attempt):
                raise RunError("invalid_trial_receipt")
            return saved
        if receipt.exists() or done.exists():
            raise RunError("unknown_attempt")
        attempt = owner(marker)
        publish(marker, attempt.encode())
        token = checkpoint.set(phase)
        try:
            phase("E04" if mode == "serial" else "E08")
            stage = root.parent / mode
            bundle = maven.build(spec.image, root, stage, attempt, cache, contract_hash, mode)
            phase("E05")
            data = trial.drive(
                work, stage, run, attempt, spec.runtime, bundle, mode, phase, spec.case == "dirty"
            )
            item = Sample(
                attempt_id=attempt,
                scope=fixtures.scope(run, attempt),
                build=bundle,
                data=data,
                snapshot=snapshot,
                contract_hash=contract_hash,
            )
            publish(receipt, item.model_dump_json().encode())
            return item
        finally:
            checkpoint.reset(token)
            release(marker)

    try:
        with writer(job):
            # 先处理旧进程留下的资源。取消、过期、输入漂移都不能跳过它。
            if indexing.exists():
                reap_index()
            for pending in (job / "serial.started", job / "parallel.started"):
                if pending.is_file() and not pending.with_suffix(".done").exists():
                    release(pending)
            phase("E01")
            if spec != plan(spec.case) or materialize(work) != snapshot:
                raise RunError("profile_or_snapshot_changed")
            phase("E02")
            if spec.fingerprint != contract_hash:
                raise RunError("contract_changed")
            lab.check()
            fixtures.fixture(work)
            statement = source.mapper((work / source.XML).read_text("utf8"))
            r = r.model_copy(update={"sql": statement})
            if statement.dynamic:
                raise RunError("dynamic_mapper")
            phase("E03")
            with tempfile.TemporaryDirectory(prefix="ca-") as tmp:
                root = Path(tmp) / "src"
                if materialize(work, root, maven=True) != snapshot:
                    raise RunError("snapshot_changed")
                maven.overlay(root)
                for mode in ("serial", "parallel"):
                    if mode == "parallel":
                        phase("E07")
                        catalog = Path(tmp) / "catalog"
                        catalog.mkdir()
                        publish(indexing, job.name.encode())
                        token = checkpoint.set(phase)
                        try:
                            probes = maven.index(spec.image, root, catalog, job.name)
                            indexing.unlink()
                        finally:
                            checkpoint.reset(token)
                            if indexing.exists():
                                reap_index()
                        maven.instrument(root, probes)
                        r.probes.extend(probes)
                    sample = execute(mode, root)
                    r.trials.append(sample)
                    phase("E12")
                    if sample.data.verdict == "invalid":
                        raise RunError(sample.data.diagnostic or "invalid_observation")
                    if mode == "serial" and sample.data.verdict != "passed":
                        raise RunError("failed_control")
            result = r.model_copy(update={"outcome": r.trials[-1].data.verdict, "cleanup": cleaned})
            qualify(result)
            return result
    except (
        RunError,
        OSError,
        ValueError,
        KeyError,
        BadZipFile,
        RuntimeError,
        subprocess.TimeoutExpired,
    ) as exc:
        reason = str(exc) if isinstance(exc, RunError) else type(exc).__name__
        if reason == "run_busy":
            # 上一代 worker 尚在释放资源，不能抢先发布终态。
            raise
        outcome = {
            "unknown_attempt": "unknown",
            "cancelled": "cancelled",
            "deadline": "timeout",
            "process_limit": "timeout",
            "TimeoutExpired": "timeout",
            "app_readiness_timeout": "timeout",
        }.get(reason, "invalid")
        return r.model_copy(
            update={
                "reason": reason if cleaned else "cleanup_failed",
                "outcome": outcome if cleaned else "invalid",
                "cleanup": cleaned,
            }
        )
    finally:
        emit("E14")
        r.nodes.append("E14")
