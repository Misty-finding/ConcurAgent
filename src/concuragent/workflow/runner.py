"""Deterministic orchestration for the Group Buy lock-order entry."""

import json
import re
from asyncio import to_thread
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from uuid import uuid4

from concuragent.contracts.profiles import (
    BudgetProfile,
    check_stage_admittance,
    preflight_jdk,
    single_entry_m1a_budget,
)
from concuragent.contracts.run import RunError
from concuragent.contracts.workflow import (
    AnalysisUnit,
    ArtifactRef,
    BudgetStage,
    BudgetSummary,
    SnapshotIdentity,
    TraceQuality,
    TrialResult,
    VerdictKind,
    WorkflowModel,
    WorkflowReport,
)
from concuragent.projects.adapter import TrialMode
from concuragent.storage.artifacts import digest, publish
from concuragent.storage.workflow import (
    OperationKind,
    OperationReceipt,
    OperationState,
    WorkflowStore,
)

from ._execution import ADAPTER, JDK, BuildSpec, M1aDeps, file_digests, trace_quality
from .report import (
    RECOVERY_LIMIT,
    ArtifactManifest,
    ArtifactManifestEntry,
    CleanupState,
    build_m1a_report,
    persist_report,
    put_evidence,
)

_TASK = "group-buy-market"
_REPO = Path(__file__).resolve().parents[3]
type _OutcomeStatus = Literal["done", "blocked", "failed", "cleanup_pending"]


class M1aOutcome(WorkflowModel):
    status: _OutcomeStatus
    attempt_id: str
    report: WorkflowReport
    report_ref: ArtifactRef
    manifest_ref: ArtifactRef
    snapshot: SnapshotIdentity | None
    trace_quality: TraceQuality | None
    error_code: str | None = None
    recovery_limit: str = RECOVERY_LIMIT


def _json(value: object) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


def _code(exc: Exception) -> str:
    return str(exc) if isinstance(exc, RunError) else type(exc).__name__


@dataclass(slots=True)
class _Execution:
    store: WorkflowStore
    deps: M1aDeps
    run_id: str
    artifacts_dir: Path
    job: Path
    spec: BuildSpec
    budget: BudgetProfile = field(default_factory=single_entry_m1a_budget)
    stage: BudgetStage = BudgetStage.PREFLIGHT
    artifacts: list[ArtifactManifestEntry] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    trials: list[TrialResult] = field(default_factory=list)
    owners: list[str] = field(default_factory=list)
    units: tuple[AnalysisUnit, ...] = ()
    snapshot: SnapshotIdentity | None = None
    trace: TraceQuality | None = None
    cleanup_state: CleanupState = "pending"

    async def event(self, kind: str, status: str, **refs: object) -> None:
        await self.store.append_event(self.run_id, self.stage.value, _TASK, kind, status, refs)

    async def admit(self, stage: BudgetStage, **context: object) -> None:
        self.stage = stage
        limits = next(item for item in self.budget.stages if item.stage is stage)
        result = check_stage_admittance(self.budget, stage, 0, 0, ())
        await self.store.admit_stage(
            self.run_id,
            _TASK,
            stage.value,
            result,
            dict(
                requests_used=0,
                tokens_used=0,
                profile_id=self.budget.profile_id,
                max_requests=limits.max_requests,
                max_tokens=limits.max_tokens,
                max_turns=self.budget.max_turns,
                wall_time=limits.wall_time_seconds,
                required_refs=limits.required_refs,
                degrade_target=limits.degrade_target,
                **context,
            ),
        )
        if result != "allow":
            raise RunError(f"{stage.value}_{result}")

    def text(self, name: str, body: str) -> ArtifactManifestEntry:
        entry = put_evidence(self.artifacts_dir, name, body)
        self.artifacts.append(entry)
        return entry

    def evidence(self, name: str, model: WorkflowModel) -> ArtifactManifestEntry:
        return self.text(name, model.model_dump_json())

    async def begin(self, kind: OperationKind, inputs: object) -> OperationReceipt:
        key = digest(_json(inputs).encode("utf-8"))
        row = await self.store.record_operation(self.run_id, _TASK, kind, key)
        if row.state != "pending":
            raise RunError(f"{kind}_already_{row.state}")
        await self.store.update_operation(row.op_id, "running")
        await self.event(kind, "running", op_id=row.op_id, input_hash=key, inputs=inputs)
        return row

    async def end(
        self,
        row: OperationReceipt,
        state: OperationState,
        *,
        result: str | None = None,
        reason: str | None = None,
    ) -> None:
        await self.store.update_operation(row.op_id, state, result_ref=result)
        await self.event(
            row.kind,
            state,
            op_id=row.op_id,
            input_hash=row.input_hash,
            result_ref=result,
            reason=reason,
        )

    async def preflight(self, observed_class_major: int | None) -> bool:
        await self.admit(BudgetStage.PREFLIGHT)
        probe = await to_thread(self.deps.probe, self.spec.image, self.spec.image_digest)
        jdk = preflight_jdk(
            JDK, observed_class_major, self.spec.observed_jvm_flags, self.spec.image_digest
        )
        cap_ref = self.evidence("capabilities.json", probe)
        jdk_ref = self.evidence("jdk-preflight.json", jdk)
        self.gaps.extend((*probe.reasons, *jdk.reasons))
        if probe.status == "blocked" and not probe.reasons:
            self.gaps.append("capability_probe_blocked")
        if probe.status == "ok" and probe.image_digest != self.spec.image_digest:
            self.gaps.append("target_image_digest_mismatch")
        if self.spec.image not in (ADAPTER.manifest().image_tag, self.spec.image_digest):
            self.gaps.append("build_image_mismatch")
        await self.event(
            "preflight",
            "blocked" if self.gaps else "done",
            capabilities=cap_ref.sha256,
            jdk=jdk_ref.sha256,
            reasons=self.gaps,
        )
        return not self.gaps

    async def execute(self, source: Path) -> None:
        await self.admit(BudgetStage.ENVIRONMENT)
        self.job.mkdir(parents=True, exist_ok=False)
        self.owners.append(self.spec.owner)
        plan = ADAPTER.prepare_environment(self.run_id, self.spec.owner)
        env_ref = self.evidence("environment-plan.json", plan)
        config = (_REPO / plan.effective_config_ref.path).read_bytes()
        if digest(config) != plan.effective_config_ref.sha256:
            raise RunError("effective_config_changed")
        self.text("application.properties", config.decode("utf-8"))
        self.evidence("adapter-manifest.json", ADAPTER.manifest())
        receipt = await self.deps.bootstrap(plan, self.store, self.run_id, _TASK)
        if receipt.state != "done":
            raise RunError(receipt.reasons[0] if receipt.reasons else "environment_not_ready")
        await self.event("environment_ready", "done", plan=env_ref.sha256, op_id=receipt.op_id)

        work = self.job / "workspace"
        suite = source.parent if source.name == _TASK else source
        unit = await to_thread(ADAPTER.resolve_app, suite, _TASK)
        self.units = (
            AnalysisUnit.model_validate(unit.model_dump(include=set(AnalysisUnit.model_fields))),
        )
        if not unit.dynamic_supported:
            raise RunError("unit_unavailable")
        base_sha = await to_thread(self.deps.prepare_workspace, Path(unit.root_path), work)
        files = await to_thread(file_digests, work)
        manifest = self.text(
            "snapshot-files.json", _json({"source_fingerprint": base_sha, "files": files})
        )
        self.snapshot = SnapshotIdentity(
            snapshot_id=manifest.sha256,
            source_root=unit.root_path,
            manifest_sha256=manifest.sha256,
            file_count=len(files),
            jdk_profile_id=JDK.profile_id,
            maven_version="unobserved",
            created_at=self.deps.now().isoformat(),
        )
        await self.event("workspace_prepared", "done", snapshot=manifest.sha256)

        await self.build_and_trial(work, "serial", self.spec)
        parallel_owner = digest(f"{self.spec.owner}:parallel".encode("ascii"))[:32]
        self.owners.append(parallel_owner)
        parallel = self.spec.model_copy(update={"owner": parallel_owner})
        await self.build_and_trial(work, "parallel", parallel)
        serial, concurrent = self.trials
        if serial.fixture_digest != concurrent.fixture_digest:
            raise RunError("fixture_digest_mismatch")
        if serial.fixture_digest != plan.fixture_digest:
            raise RunError("fixture_digest_unapproved")
        if not serial.assertions_passed or not concurrent.assertions_passed:
            raise RunError("trial_assertion_failed")
        await self.admit(BudgetStage.RAPID)
        await self.event("rapid", "skipped", reason="rapid_trace_unavailable")

    async def build_and_trial(self, work: Path, mode: TrialMode, spec: BuildSpec) -> None:
        await self.admit(BudgetStage.BUILD, mode=mode)
        stage = self.job / mode
        summary = spec.model_dump(mode="json", exclude={"observed_jvm_flags"})
        build_op = await self.begin("build", (mode, summary, str(self.job)))
        try:
            if mode == "parallel":
                catalog = self.job / "catalog"
                catalog.mkdir()
                anchors = await to_thread(
                    self.deps.instrument,
                    work,
                    catalog,
                    image_digest=spec.image_digest,
                    owner=spec.owner,
                )
                ref = self.text(
                    "probe-anchors.json", _json([a.model_dump(mode="json") for a in anchors])
                )
                await self.event("instrumented", "done", anchors=ref.sha256)
            built = await to_thread(self.deps.build, work, stage, spec, mode)
            if built.class_major != spec.observed_class_major:
                raise RunError("built_class_major_mismatch")
            raw = await to_thread((stage / "app.jar").read_bytes)
            if digest(raw) != built.bundle.sha:
                raise RunError("jar_changed")
            jar = ArtifactManifestEntry(
                ref=f"{mode}-app.jar",
                path=str(self.artifacts_dir / built.bundle.sha),
                sha256=built.bundle.sha,
            )
            await to_thread(publish, Path(jar.path), raw)
            self.artifacts.append(jar)
            build = self.text(
                f"{mode}-build.json",
                _json(
                    {
                        "build": built.model_dump(mode="json"),
                        "image_digest": spec.image_digest,
                        "mode": mode,
                        "jdk_profile": JDK.model_dump(mode="json"),
                    }
                ),
            )
        except Exception as exc:
            await self.end(build_op, "failed", reason=_code(exc))
            raise
        await self.end(build_op, "done", result=build.sha256)
        if mode == "serial" and self.snapshot is not None:
            self.snapshot = self.snapshot.model_copy(update={"maven_version": built.maven_version})

        await self.admit(BudgetStage.RUN, mode=mode)
        # The legacy harness owns fixture reset and app launch inside trial.drive. Journal both
        # before calling it. On exception we cannot tell which side effects actually happened.
        inputs = (mode, spec.owner, build.sha256)
        fixture = await self.begin("fixture_reset", inputs)
        launch = await self.begin("app_launch", inputs)
        worker = await self.begin("worker_trial", inputs)
        try:
            data = await to_thread(
                self.deps.run_trial,
                work,
                stage,
                self.run_id,
                spec.owner,
                spec.image_digest,
                built.bundle,
                mode,
            )
            observation = data.observation
            if observation.mode != mode:
                raise RunError("trial_mode_mismatch")
            obs_ref = self.text(f"{mode}-observation.json", observation.model_dump_json())
            verdict = observation.verdict
            statuses: dict[str, Literal["passed", "failed", "inconclusive"]] = {
                "passed": "passed",
                "violated": "failed",
                "invalid": "inconclusive",
            }
            evidence = [build, jar, obs_ref]
            if mode == "parallel":
                self.trace = trace_quality(observation)
                evidence.append(self.evidence("trace-quality.json", self.trace))
            result = TrialResult(
                trial_id=worker.op_id,
                mode="serial_baseline" if mode == "serial" else "parallel_trial",
                seed=0,
                fixture_digest=data.fixture_digest,
                artifact_refs=tuple(a.as_ref() for a in evidence),
                assertions_passed=verdict == "passed",
                status=statuses[verdict],
            )
            ref = self.evidence(f"{mode}-trial.json", result)
        except Exception as exc:
            await self.end(fixture, "unknown", reason=_code(exc))
            await self.end(launch, "unknown", reason=_code(exc))
            await self.end(worker, "failed", reason=_code(exc))
            raise
        await self.end(fixture, "done", result=ref.sha256)
        await self.end(launch, "done", result=ref.sha256)
        await self.end(worker, "done", result=ref.sha256)
        self.trials.append(result)
        await self.event(
            "trial_result",
            result.status,
            mode=mode,
            artifact=ref.sha256,
            fixture=data.fixture_digest,
        )

    async def cleanup(self) -> None:
        await self.admit(BudgetStage.CLEANUP)
        if not self.owners:
            await self.event("cleanup", "skipped", reason="no_owned_resources")
            return
        self.cleanup_state = "done"
        for owner in reversed(self.owners):
            op = await self.begin("cleanup", {"owner": owner, "job": str(self.job)})
            try:
                await to_thread(self.deps.cleanup, self.run_id, self.job, owner)
            except Exception as exc:
                self.cleanup_state = "cleanup_pending"
                self.gaps.append(f"cleanup_pending: {_code(exc)}")
                await self.end(op, "cleanup_pending", reason=_code(exc))
            else:
                await self.end(op, "done")

    async def report(
        self, status: _OutcomeStatus
    ) -> tuple[WorkflowReport, ArtifactRef, ArtifactRef]:
        await self.admit(BudgetStage.REPORT)
        absence = None
        if self.snapshot is None:
            self.gaps.append("snapshot_not_captured")
            absence = self.text(
                "snapshot-status.json", _json({"status": "not_captured", "gaps": self.gaps})
            )
        else:
            self.evidence("snapshot.json", self.snapshot)
        verdict = {
            "done": VerdictKind.NOT_REPRODUCED,
            "blocked": VerdictKind.BLOCKED,
            "failed": VerdictKind.INCONCLUSIVE,
            "cleanup_pending": VerdictKind.PARTIAL,
        }[status]
        report = build_m1a_report(
            self.snapshot,
            snapshot_absence=absence,
            units=self.units,
            trials=tuple(self.trials),
            trace_quality=self.trace,
            verdict=verdict,
            cleanup_state=self.cleanup_state,
            gaps=tuple(self.gaps),
            budget_summary=BudgetSummary(
                profile_id=self.budget.profile_id,
                requests_used=0,
                tokens_used=0,
                max_requests=self.budget.global_max_requests,
                max_tokens=self.budget.global_max_tokens,
            ),
        )
        report_ref, manifest_ref = await to_thread(
            persist_report,
            self.artifacts_dir,
            report,
            ArtifactManifest(run_id=self.run_id, entries=tuple(self.artifacts)),
        )
        await self.event(
            "report_persisted", "done", report=report_ref.sha256, manifest=manifest_ref.sha256
        )
        return report, report_ref, manifest_ref


@dataclass(frozen=True, slots=True)
class M1aRunner:
    """Run once against an existing runs row. Recovery and reruns belong to M1b."""

    store: WorkflowStore
    deps: M1aDeps = field(default_factory=M1aDeps)

    async def run(
        self,
        run_id: str,
        source_root: Path,
        *,
        image: str,
        image_digest: str,
        observed_class_major: int | None,
        observed_jvm_flags: tuple[str, ...] = (),
        owner: str | None = None,
        artifacts_dir: Path | None = None,
        work_root: Path | None = None,
    ) -> M1aOutcome:
        owner = uuid4().hex if owner is None else owner
        if not re.fullmatch(r"[0-9a-f]{32}", owner):
            raise RunError("invalid_owner")
        source = await to_thread(source_root.resolve)
        root = _REPO / ".concuragent" / "m1a" / digest(run_id.encode("utf-8"))
        artifacts = await to_thread((artifacts_dir or root / "artifacts").resolve)
        work = await to_thread((work_root or root / "work").resolve)
        if artifacts.is_relative_to(source) or work.is_relative_to(source):
            raise RunError("outputs_inside_source")
        await self.store.create_task(run_id, _TASK, "single_entry", str(source), "preflight")
        await self.store.set_schema_version(run_id, 1)
        await self.store.transition_task(run_id, _TASK, "running")
        attempt = await self.store.record_attempt(run_id, _TASK)
        spec = BuildSpec(
            image=image,
            image_digest=image_digest,
            owner=owner,
            observed_class_major=JDK.class_major,
            observed_jvm_flags=observed_jvm_flags,
        )
        state = _Execution(
            self.store, self.deps, run_id, artifacts, work / attempt.attempt_id, spec
        )
        await state.event("attempt_started", "running", attempt_id=attempt.attempt_id)
        status: _OutcomeStatus = "done"
        error = None
        try:
            if await state.preflight(observed_class_major):
                await state.execute(source)
            else:
                status, error = "blocked", state.gaps[0]
        except Exception as exc:
            status, error = "failed", _code(exc)
            state.gaps.append(error)
            await state.event("stage_failed", "failed", reason=error)
        finally:
            try:
                await state.cleanup()
            except Exception as exc:
                state.cleanup_state = "cleanup_pending"
                state.gaps.append(f"cleanup_pending: {_code(exc)}")
                await state.event("cleanup", "cleanup_pending", reason=_code(exc))
        if state.cleanup_state == "cleanup_pending":
            status, error = "cleanup_pending", error or "cleanup_pending"
        try:
            report, report_ref, manifest_ref = await state.report(status)
        except Exception as exc:
            await self.store.finish_attempt(
                attempt.attempt_id, "failed", error_code=error or _code(exc)
            )
            await self.store.transition_task(run_id, _TASK, "failed")
            await state.event("report_failed", "failed", reason=_code(exc))
            raise
        terminal: Literal["done", "failed"] = "done" if status == "done" else "failed"
        await self.store.finish_attempt(
            attempt.attempt_id, terminal, artifact_ref=report_ref.sha256, error_code=error
        )
        await self.store.transition_task(run_id, _TASK, terminal, checkpoint_ref=report_ref.sha256)
        await state.event("attempt_finished", status, attempt_id=attempt.attempt_id, reason=error)
        return M1aOutcome(
            status=status,
            attempt_id=attempt.attempt_id,
            report=report,
            report_ref=report_ref,
            manifest_ref=manifest_ref,
            snapshot=state.snapshot,
            trace_quality=state.trace,
            error_code=error,
        )
