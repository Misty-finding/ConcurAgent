"""Read sealed evidence and recompute coverage and HB without starting tools."""

from dataclasses import asdict, dataclass, replace
from pathlib import Path

from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import digest, get

from ..diagnosis import Verdict
from ..jvm import analysis, trace
from ..study.catalog import Json, encode
from .closure import verify_closure
from .contracts import FrozenPlan, ModuleSpec
from .coverage import Coverage, assess_coverage
from .events import verify_events
from .evidence import JobProfile, Pair, RawAttempt, Toolchain, attempt_id, checked_build
from .plan import canonical, load, load_frozen
from .receipts import AttemptReceipt, Quality, classify


@dataclass(frozen=True, slots=True)
class Review:
    quality: Quality
    reason: str
    coverage: Coverage | None = None
    rows: tuple[Json, ...] = ()
    build_ref: str | None = None
    refs: tuple[str, ...] = ()


def review_attempt(
    objects: Path, plan: FrozenPlan, module: ModuleSpec, receipt: AttemptReceipt
) -> Review:
    plan_ref = digest(canonical(plan).encode())
    profile = JobProfile(schema_version=1, scope=plan.scope, plan_ref=plan_ref)
    if (
        receipt.run_id != plan.scope.run_id
        or receipt.plan_ref != plan_ref
        or receipt.entry_id != plan.proposal.entry_id
        or receipt.attempt_id != attempt_id(profile, receipt.job_id, receipt.mode)
    ):
        raise RunError("attempt_mismatch")
    if receipt.raw_ref is None:
        if receipt.execution == "returned":
            return Review("incomplete", "missing_original")
        return Review("not_checked", receipt.reason)
    raw = load(objects, receipt.raw_ref, RawAttempt)
    key = next(e.case_key for e in module.entries if e.entry_id == plan.proposal.entry_id)
    if (raw.job, raw.job_id, raw.attempt_id, raw.entry_id, raw.mode, raw.case_key) != (
        profile,
        receipt.job_id,
        receipt.attempt_id,
        receipt.entry_id,
        receipt.mode,
        key,
    ):
        raise RunError("attempt_mismatch")
    refs = [receipt.raw_ref, raw.build_ref, *raw.trace_refs.values()]
    if raw.stdout_ref:
        get(objects, raw.stdout_ref)
        refs.append(raw.stdout_ref)
    if not raw.trace_refs.keys() <= set(trace.FILES):
        raise RunError("unexpected_trace")
    files = {name: get(objects, ref) for name, ref in raw.trace_refs.items()}
    try:
        build, source, fields = checked_build(
            objects, raw.build_ref, module, plan.module_ref, plan.scope, plan.proposal.field
        )
    except RunError as exc:
        if str(exc) in ("missing_artifact", "corrupt_artifact"):
            raise
        return Review("invalid", str(exc), build_ref=raw.build_ref, refs=tuple(refs))
    refs.extend([build.class_ref, build.source_ref])
    fallback = Review("not_checked", receipt.reason, build_ref=raw.build_ref, refs=tuple(refs))
    if receipt.execution != "returned":
        return fallback
    if raw.stdout_ref is None:
        return replace(fallback, quality="incomplete", reason="missing_stdout")
    if receipt.mode == "control":
        if files:
            raise RunError("unexpected_control_trace")
        return replace(fallback, quality="eligible", reason="control_returned")
    if files.keys() != set(trace.FILES):
        return replace(fallback, quality="incomplete", reason="missing_trace")
    if any(value.startswith("invalid-utf8/base64:") for value in files.values()):
        return replace(fallback, quality="invalid", reason="malformed_trace")
    try:
        rows = verify_events(files, receipt.attempt_id, module, build.class_sha, fields, source)
        verify_closure(rows, source, module, receipt.entry_id, plan.proposal.field)
    except (RunError, ValueError, KeyError, IndexError, TypeError) as exc:
        reason = str(exc) if isinstance(exc, RunError) else "malformed_trace"
        quality: Quality = (
            "incomplete"
            if reason
            in {
                "incomplete_trace",
                "thread_gap",
                "monitor_gap",
                "sequence_gap",
                "unclosed_execution",
            }
            else "invalid"
        )
        return replace(fallback, quality=quality, reason=reason)
    return replace(
        fallback,
        quality="eligible",
        reason="trace_verified",
        coverage=assess_coverage(plan, module, rows),
        rows=tuple(rows),
    )


def inspect_pair(folder: Path, profile: JobProfile, job_id: str, result: Pair) -> Json:
    if result.job != profile or result.job_id != job_id:
        raise RunError("experiment_mismatch")
    plan = load_frozen(folder, profile.scope, profile.plan_ref)
    objects = folder / "objects"
    module = load(objects, plan.module_ref, ModuleSpec)
    load(objects, profile.scope.toolchain_ref, Toolchain)
    control, capture = result.receipts
    if (control.mode, capture.mode) != ("control", "capture") or {
        r.job_id for r in result.receipts
    } != {job_id}:
        raise RunError("attempt_mismatch")
    checks = [review_attempt(objects, plan, module, r) for r in result.receipts]
    for receipt, review in zip(result.receipts, checks, strict=True):
        if (receipt.quality, receipt.coverage, receipt.reason) != (
            review.quality,
            review.coverage.status if review.coverage else "not_checked",
            review.reason,
        ):
            raise RunError("receipt_mismatch")
    left, right = checks
    if right.build_ref and left.build_ref != right.build_ref:
        raise RunError("build_mismatch")
    refs = [profile.plan_ref, plan.module_ref, profile.scope.toolchain_ref, *left.refs, *right.refs]
    verdict: Verdict = "inconclusive"
    reason = right.reason
    witness: list[Json] = []
    if result.engine:
        if classify(control) != "control_ok" or classify(capture) not in ("gap", "review"):
            raise RunError("unqualified_analysis")
        rows = list(right.rows)
        projected, mapping = trace.projection(rows)
        engine = result.engine
        if get(objects, engine.projection_ref) != projected or get(
            objects, engine.map_ref
        ) != encode(mapping):
            raise RunError("wrong_projection")
        refs.extend((engine.projection_ref, engine.map_ref))
        if engine.stdout_ref:
            refs.append(engine.stdout_ref)
        stdout = get(objects, engine.stdout_ref) if engine.stdout_ref else None
        if engine.cleanup != "done":
            reason = "engine_cleanup_unverified"
        elif stdout is not None:
            try:
                alerts = analysis.alerts(stdout, projected)
            except RunError:
                reason = "invalid_engine_output"
            else:
                reason = "target_not_covered"
                if right.coverage and right.coverage.status == "covered":
                    target = module.main_class + "." + plan.proposal.field
                    races, _ = trace.independent(rows)
                    matches = [(a, b) for a, b in races if rows[b - 1]["variable"] == target]
                    suspect = any(rows[b - 1]["variable"] == target for b in alerts)
                    pair = next(((a, b) for a, b in matches if b in alerts), None)
                    if pair:
                        witness = [rows[n - 1] for n in pair]
                        verdict, reason = "confirmed", "independently_mapped_hb_witness"
                    elif matches or suspect:
                        verdict, reason = "candidate", "hb_disagreement"
                    else:
                        verdict, reason = "not_reproduced", "no_target_hb_witness_in_attempt"
        else:
            reason = engine.reason or "engine_missing"
    elif classify(control) == "control_ok" and classify(capture) in ("gap", "review"):
        reason = "engine_missing"
    return dict(
        kind="intake",
        build_refs=[left.build_ref, right.build_ref],
        schema_version=1,
        job_id=job_id,
        contract_hash=profile.plan_ref,
        entry_id=plan.proposal.entry_id,
        field=plan.proposal.field,
        citations=[c.model_dump() for c in plan.proposal.citations],
        verdict=verdict,
        outcome=verdict,
        reason=reason,
        witness=witness,
        cleanup=all(r.cleanup == "done" for r in result.receipts)
        and (result.engine is None or result.engine.cleanup == "done"),
        coverage=asdict(right.coverage) if right.coverage else None,
        trials=[{**r.model_dump(mode="json"), "disposition": classify(r)} for r in result.receipts],
        input_refs=list(dict.fromkeys(refs)),
    )
