"""每个阶段先持久声明归属。崩溃后只恢复完整收据，未决的请求绝不重发。"""

import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4
from zipfile import BadZipFile

from concuragent.contracts.run import RunError
from concuragent.infra import lab
from concuragent.memory.experience import ProfileMemory
from concuragent.storage.artifacts import publish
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

    def phase(node: str = "") -> None:
        if node:
            emit(node)
            r.nodes.append(node)
        if cancel():
            raise RunError("cancelled")

    def execute(mode: Mode, root: Path) -> Sample:
        nonlocal cleaned
        marker = job / (mode + ".started")
        receipt = marker.with_suffix(".json")
        done = marker.with_suffix(".done")
        old = marker.is_file()
        attempt = marker.read_text("ascii") if old else uuid4().hex
        if not old:
            publish(marker, attempt.encode())
        scope = fixtures.scope(run, attempt)
        try:
            if old:
                if not receipt.is_file():
                    raise RunError("unknown_attempt")
                saved = Sample.model_validate_json(receipt.read_bytes())
                if (
                    saved.attempt_id,
                    saved.scope,
                    saved.snapshot,
                    saved.contract_hash,
                    saved.data.mode,
                ) != (attempt, scope, snapshot, contract_hash, mode):
                    raise RunError("invalid_trial_receipt")
                return saved
            token = checkpoint.set(phase)
            try:
                phase("E04" if mode == "serial" else "E08")
                stage = root.parent / mode
                bundle = maven.build(spec.image, root, stage, attempt, cache, contract_hash)
                phase("E05")
                data = trial.drive(
                    work,
                    stage,
                    run,
                    attempt,
                    spec.runtime,
                    bundle,
                    mode,
                    phase,
                    spec.case == "dirty",
                )
                item = Sample(
                    attempt_id=attempt,
                    scope=scope,
                    build=bundle,
                    data=data,
                    snapshot=snapshot,
                    contract_hash=contract_hash,
                )
                publish(receipt, item.model_dump_json().encode())
                return item
            finally:
                checkpoint.reset(token)
        finally:
            if not done.exists():
                cleaned = False
                trial.cleanup(run, job, attempt)
                if receipt.exists():
                    publish(done, attempt.encode())
                cleaned = True

    try:
        with writer(job):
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
                        probes = maven.index(spec.image, root, catalog, job.name)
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
        outcome = {
            "unknown_attempt": "unknown",
            "cancelled": "cancelled",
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
