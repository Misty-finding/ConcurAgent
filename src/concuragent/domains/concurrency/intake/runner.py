"""Run one approved, same-build pair and preserve failures before analysis."""

import base64
import os
import tempfile
from collections.abc import Callable
from pathlib import Path

from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import digest, publish, put

from .. import backend
from ..business.maven import reap
from ..jvm import capture, tools, trace
from ..study.catalog import encode
from . import registry
from .contracts import FrozenPlan, ModuleSpec, Scope
from .evidence import (
    Build,
    Engine,
    JobProfile,
    Pair,
    RawAttempt,
    Toolchain,
    attempt_id,
    checked_build,
)
from .plan import canonical, load, load_frozen
from .receipts import AttemptReceipt, Cleanup, Execution, Mode, classify
from .review import inspect_pair, review_attempt


def compile_sample(
    stage: Path,
    source: bytes,
    module: ModuleSpec,
    chain: Toolchain,
    owner: str,
) -> bytes:
    (stage / module.source).write_bytes(source)
    classes = stage / "classes"
    classes.mkdir(mode=0o777)
    classes.chmod(0o777)
    backend.java(
        stage,
        chain.image,
        owner,
        "javac",
        "-proc:none",
        "-encoding",
        "UTF-8",
        "--release",
        "17",
        "-g",
        "-d",
        "classes",
        module.source,
        build=True,
    )
    target = classes.joinpath(*module.main_class.split(".")).with_suffix(".class")
    if [p for p in classes.rglob("*") if p.is_file()] != [target] or target.is_symlink():
        raise RunError("unsupported_class_layout")
    return target.read_bytes()


def cleanup_stage(stage: Path, owner: str) -> Cleanup:
    token = backend.checkpoint.set(None)
    try:
        reap(stage, owner)
    except (RunError, OSError):
        return "failed"
    finally:
        backend.checkpoint.reset(token)
    return "done"


def initial(profile: JobProfile, job: Path, plan: FrozenPlan, mode: Mode) -> AttemptReceipt:
    return AttemptReceipt(
        schema_version=1,
        run_id=profile.scope.run_id,
        job_id=job.name,
        attempt_id=attempt_id(profile, job.name, mode),
        plan_ref=profile.plan_ref,
        entry_id=plan.proposal.entry_id,
        mode=mode,
        execution="not_started",
        quality="not_checked",
        coverage="not_checked",
        cleanup="done",
        reason="control_required" if mode == "capture" else "build_required",
        raw_ref=None,
    )


def persist(job: Path, receipt: AttemptReceipt) -> None:
    publish(job / f"intake-{receipt.mode}.json", canonical(receipt).encode())


def _run(
    stage: Path,
    objects: Path,
    job: Path,
    profile: JobProfile,
    plan: FrozenPlan,
    module: ModuleSpec,
    chain: Toolchain,
    code: bytes,
    build_ref: str,
    mode: Mode,
    check: Callable[[], None],
) -> AttemptReceipt:
    seed = initial(profile, job, plan, mode)
    target = stage.joinpath(*module.main_class.split(".")).with_suffix(".class")
    target.parent.mkdir(parents=True)
    target.write_bytes(code)
    key = next(e.case_key for e in module.entries if e.entry_id == plan.proposal.entry_id)
    args = ["-cp", "/in", module.main_class, key]
    out = stage / "trace"
    stdout = None
    execution: Execution = "not_started"
    cleanup: Cleanup = "done"
    reason = "execution_not_started"
    try:
        check()
        if mode == "capture":
            tools.install_profile(
                stage,
                chain.capture(module),
                seed.attempt_id,
                module.main_class.replace(".", "/"),
                module.max_events,
            )
            args = ["-javaagent:/in/agent.jar=/in/agent.properties", *args]
        # A crash after durable intent cannot be taken as permission to send again.
        persist(
            job,
            seed.model_copy(
                update={
                    "execution": "unknown",
                    "cleanup": "pending",
                    "reason": "attempt_interrupted",
                }
            ),
        )
        check()
        execution = "unknown"
        output = tools.isolated(
            stage, chain.image, seed.attempt_id, args, capture=mode == "capture"
        )
        execution = "returned"
        stdout = put(objects, output)
        reason = "returned"
    except (RunError, OSError, UnicodeError) as exc:
        reason = str(exc) if isinstance(exc, RunError) else "execution_io"
    finally:
        if execution != "not_started":
            cleanup = cleanup_stage(stage, seed.attempt_id)
    try:
        files = capture.seal(out, objects, preserve_invalid=True)
    except (OSError, UnicodeError):
        files = {}
    original = RawAttempt(
        schema_version=1,
        job=profile,
        job_id=job.name,
        attempt_id=seed.attempt_id,
        entry_id=seed.entry_id,
        case_key=key,
        mode=mode,
        build_ref=build_ref,
        stdout_ref=stdout,
        trace_refs=files,
    )
    receipt = seed.model_copy(
        update=dict(
            execution=execution,
            cleanup=cleanup,
            reason=reason,
            raw_ref=put(objects, canonical(original)),
        )
    )
    review = review_attempt(objects, plan, module, receipt)
    receipt = receipt.model_copy(
        update=dict(
            quality=review.quality,
            reason=review.reason,
            coverage=review.coverage.status if review.coverage else "not_checked",
        )
    )
    persist(job, receipt)
    return receipt


def _engine(
    base: Path,
    objects: Path,
    plan: FrozenPlan,
    module: ModuleSpec,
    chain: Toolchain,
    capture_receipt: AttemptReceipt,
    check: Callable[[], None],
) -> Engine:
    review = review_attempt(objects, plan, module, capture_receipt)
    projected, mapping = trace.projection(list(review.rows))
    refs = dict(projection_ref=put(objects, projected), map_ref=put(objects, encode(mapping)))
    owner = digest((capture_receipt.attempt_id + ":HB").encode())[:32]
    stdout = None
    reason = ""
    try:
        check()
        output = tools.analyze(base / "HB", chain.capture(module), owner, projected)
        stdout = put(objects, output)
    except (RunError, OSError) as exc:
        reason = str(exc) if isinstance(exc, RunError) else "engine_unavailable"
    cleanup = cleanup_stage(base, owner)
    return Engine(**refs, stdout_ref=stdout, reason=reason, cleanup=cleanup)


def run_pair(
    folder: Path,
    job: Path,
    plan_ref: str,
    scope: Scope,
    check: Callable[[], None],
    *,
    replay_only: bool = False,
) -> Pair:
    profile = JobProfile(schema_version=1, scope=scope, plan_ref=plan_ref)
    if job.parent != folder / "jobs" or job.is_symlink() or job.is_junction():
        raise RunError("scope_mismatch")
    plan = load_frozen(folder, scope, plan_ref)
    objects = folder / "objects"
    module = load(objects, plan.module_ref, ModuleSpec)
    registry.verify_registration(module)
    chain = load(objects, scope.toolchain_ref, Toolchain)
    saved, marker = job / "intake-pair.json", job / "intake-pair.started"
    if any(p.is_symlink() or p.is_junction() for p in (saved, marker)):
        raise RunError("attempt_mismatch")
    if marker.exists():
        if marker.read_text("ascii") != plan_ref:
            raise RunError("attempt_mismatch")
        if saved.is_file():
            result = Pair.model_validate_json(saved.read_bytes())
            inspect_pair(folder, profile, job.name, result)
            return result
        receipts = []
        for mode in ("control", "capture"):
            path = job / f"intake-{mode}.json"
            if path.is_symlink() or path.is_junction():
                raise RunError("attempt_mismatch")
            receipts.append(
                AttemptReceipt.model_validate_json(path.read_bytes())
                if path.is_file()
                else initial(profile, job, plan, mode).model_copy(
                    update={"cleanup": "pending", "reason": "interrupted_pair"}
                )
            )
        result = Pair(
            schema_version=1, job=profile, job_id=job.name, receipts=tuple(receipts), engine=None
        )
        inspect_pair(folder, profile, job.name, result)
        return result
    if saved.exists():
        raise RunError("attempt_mismatch")
    if replay_only:
        control = initial(profile, job, plan, "control").model_copy(
            update={"reason": "approval_stale"}
        )
        sampled = initial(profile, job, plan, "capture").model_copy(
            update={"reason": "approval_stale"}
        )
        return Pair(
            schema_version=1, job=profile, job_id=job.name, receipts=(control, sampled), engine=None
        )
    check()
    try:
        with marker.open("xb") as handle:
            handle.write(plan_ref.encode("ascii"))
            handle.flush()
            os.fsync(handle.fileno())
    except FileExistsError:
        return run_pair(folder, job, plan_ref, scope, check, replay_only=True)
    control, sampled = initial(profile, job, plan, "control"), initial(
        profile, job, plan, "capture"
    )
    engine = None
    token = backend.checkpoint.set(check)
    try:
        with tempfile.TemporaryDirectory(prefix="concur-intake-") as temporary:
            stage = Path(temporary)
            compiler = digest((control.attempt_id + ":build").encode())[:32]
            try:
                if registry.current_toolchain() != chain:
                    raise RunError("toolchain_drift")
                source = (folder / "work" / module.source).read_bytes()
                if digest(source) != module.source_sha:
                    raise RunError("source_drift")
                (stage / "build").mkdir()
                code = compile_sample(stage / "build", source, module, chain, compiler)
                build = Build(
                    schema_version=1,
                    module_ref=plan.module_ref,
                    toolchain_ref=scope.toolchain_ref,
                    source_ref=put(objects, source.decode("utf-8")),
                    class_ref=put(objects, base64.b64encode(code).decode()),
                    class_sha=digest(code),
                )
                build_ref = put(objects, canonical(build))
                checked_build(
                    objects, build_ref, module, plan.module_ref, scope, plan.proposal.field
                )
            except (RunError, OSError) as exc:
                control = control.model_copy(
                    update=dict(
                        reason=str(exc) if isinstance(exc, RunError) else "compile_io",
                        cleanup=(
                            cleanup_stage(stage, compiler) if (stage / "build").exists() else "done"
                        ),
                    )
                )
                persist(job, control)
            else:
                control = _run(
                    stage / "control",
                    objects,
                    job,
                    profile,
                    plan,
                    module,
                    chain,
                    code,
                    build_ref,
                    "control",
                    check,
                )
                if classify(control) == "control_ok":
                    sampled = _run(
                        stage / "capture",
                        objects,
                        job,
                        profile,
                        plan,
                        module,
                        chain,
                        code,
                        build_ref,
                        "capture",
                        check,
                    )
                    if classify(sampled) in ("gap", "review"):
                        engine = _engine(stage, objects, plan, module, chain, sampled, check)
    finally:
        backend.checkpoint.reset(token)
    persist(job, sampled)
    result = Pair(
        schema_version=1, job=profile, job_id=job.name, receipts=(control, sampled), engine=engine
    )
    inspect_pair(folder, profile, job.name, result)
    publish(saved, canonical(result).encode())
    return result
