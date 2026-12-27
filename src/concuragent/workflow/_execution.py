"""Adapters and evidence from the existing Group Buy harness."""

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from zipfile import ZipFile

from concuragent.contracts.profiles import jdk17_bytecode8_profile
from concuragent.contracts.run import RunError
from concuragent.contracts.workflow import EnvironmentPlan, Sha256, TraceQuality, WorkflowModel
from concuragent.domains.concurrency.business import maven
from concuragent.domains.concurrency.business.oracle import Observation
from concuragent.projects.adapter import BuildBundle, TrialMode
from concuragent.projects.group_buy import GroupBuySuiteAdapter
from concuragent.storage.artifacts import digest
from concuragent.storage.workflow import WorkflowStore

from .environment import EnvironmentReceipt, LabProbeResult, bootstrap_lab, probe_capabilities

ADAPTER = GroupBuySuiteAdapter()
JDK = jdk17_bytecode8_profile()


def file_digests(work: Path) -> dict[str, str]:
    return {
        path.relative_to(work).as_posix(): digest(path.read_bytes())
        for path in sorted(work.rglob("*"))
        if path.is_file()
    }


class BuildSpec(WorkflowModel):
    image: str
    image_digest: str
    owner: str
    observed_class_major: int
    observed_jvm_flags: tuple[str, ...]


class BuildEvidence(WorkflowModel):
    bundle: BuildBundle
    class_major: int
    maven_version: str


class TrialEvidence(WorkflowModel):
    fixture_digest: Sha256
    observation: Observation


class _Instrument(Protocol):
    def __call__(
        self, work: Path, catalog_stage: Path, *, image_digest: str, owner: str
    ) -> tuple[maven.Anchor, ...]: ...


def _build(work: Path, stage: Path, spec: BuildSpec, mode: TrialMode) -> BuildEvidence:
    result = ADAPTER.build(
        work,
        stage,
        image=spec.image,
        image_digest=spec.image_digest,
        observed_class_major=spec.observed_class_major,
        observed_jvm_flags=spec.observed_jvm_flags,
        owner=spec.owner,
        mode=mode,
    )
    if result.bundle is None:
        raise RunError(result.reasons[0])
    with ZipFile(stage / "app.jar") as jar:
        with jar.open("BOOT-INF/classes/cn/bugstack/Application.class") as klass:
            major = ADAPTER.class_major(klass.read(8))
    if major != spec.observed_class_major:
        raise RunError("built_class_major_mismatch")
    versions = maven.isolated(spec.image_digest, work, stage, spec.owner, "mvn", "-B", "-v")
    version = re.search(r"Apache Maven ([0-9.]+)", versions)
    java = re.search(r"Java version: ([0-9]+)", versions)
    if not version or not java or int(java[1]) != JDK.runtime_jdk:
        raise RunError("build_toolchain_unverified")
    return BuildEvidence(bundle=result.bundle, class_major=major, maven_version=version[1])


def _trial(
    work: Path,
    stage: Path,
    run_id: str,
    owner: str,
    image: str,
    bundle: BuildBundle,
    mode: TrialMode,
) -> TrialEvidence:
    fixture = ADAPTER.fixture_digest(work)
    observation = ADAPTER.run_trial(work, stage, run_id, owner, image, bundle, mode, lambda _: None)
    return TrialEvidence(fixture_digest=fixture, observation=observation)


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class M1aDeps:
    """Blocking adapter calls are sent to a worker thread; bootstrap owns its SQLite writes."""

    probe: Callable[[str, str], LabProbeResult] = probe_capabilities
    bootstrap: Callable[
        [EnvironmentPlan, WorkflowStore, str, str], Awaitable[EnvironmentReceipt]
    ] = bootstrap_lab
    prepare_workspace: Callable[[Path, Path], str] = ADAPTER.prepare_workspace
    instrument: _Instrument = ADAPTER.instrument_parallel
    build: Callable[[Path, Path, BuildSpec, TrialMode], BuildEvidence] = _build
    run_trial: Callable[[Path, Path, str, str, str, BuildBundle, TrialMode], TrialEvidence] = _trial
    cleanup: Callable[[str, Path, str], None] = ADAPTER.cleanup
    now: Callable[[], datetime] = _now


def trace_quality(observation: Observation) -> TraceQuality:
    entries = sum(
        re.fullmatch(r"CA_MARK entry [0-9]+", mark) is not None for mark in observation.marks
    )
    locks = sum(
        re.fullmatch(r"CA_MARK lock [0-9]+", mark) is not None for mark in observation.marks
    )
    complete = (
        entries == 16
        and 1 <= locks <= 16
        and entries + locks == len(observation.marks)
        and observation.threads >= 2
    )
    gaps = ("rapid_trace_unavailable",)
    return TraceQuality(
        target_hit=locks > 0,
        event_count=len(observation.marks),
        complete=complete,
        gaps=gaps if complete else ("incomplete_parallel_marks", *gaps),
        rapid_eligible=False,
    )
