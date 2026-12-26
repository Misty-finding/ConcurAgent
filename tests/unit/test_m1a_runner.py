import json
import shutil
import subprocess
from asyncio import to_thread
from collections import Counter
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from zipfile import ZipFile

import pytest

from concuragent.contracts.run import RunError
from concuragent.contracts.workflow import BudgetStage, VerdictKind, WorkflowReport
from concuragent.domains.concurrency.business.oracle import EXPECTED, Observation
from concuragent.projects.adapter import BuildBundle, BuildOutcome, TrialMode
from concuragent.projects.group_buy import GroupBuySuiteAdapter
from concuragent.storage.artifacts import digest, get
from concuragent.storage.db import database
from concuragent.storage.journal import Journal
from concuragent.storage.workflow import WorkflowStore
from concuragent.workflow import (
    ArtifactManifest,
    BuildEvidence,
    BuildSpec,
    LabProbeResult,
    M1aDeps,
    M1aOutcome,
    M1aRunner,
    TrialEvidence,
    _execution,
    bootstrap_lab,
    environment,
    probe_capabilities,
    runner,
)

TASK = "group-buy-market"
TAG = "concuragent-maven:17"
IMAGE = "sha256:" + "a" * 64
OWNER = "1" * 32
FIXTURE = GroupBuySuiteAdapter().fixture_digest()


def observation(mode: TrialMode, *, valid: bool = True) -> Observation:
    marks = [f"CA_MARK entry {n % 2}" for n in range(16)] + ["CA_MARK lock 1"]
    return Observation(
        mode=mode,
        responses=["200 0000"] * (2 if mode == "serial" else 16),
        marks=marks if mode == "parallel" and valid else [],
        actual=EXPECTED,
        elapsed_ms=19,
        replica="caught_up",
        stock="0",
        reservation="leader",
        background_verified=True,
    )


def tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@dataclass
class Harness:
    root: Path
    store: WorkflowStore
    calls: list[str] = field(default_factory=list)
    fault: str = ""
    owners: list[str] = field(default_factory=list)

    def probe(self, image: str, image_digest: str) -> LabProbeResult:
        self.calls.append("probe")
        assert (image, image_digest) == (TAG, IMAGE)
        if self.fault == "docker":
            return LabProbeResult(status="blocked", reasons=("docker_daemon_unavailable",))
        if self.fault == "anonymous_block":
            return LabProbeResult(status="blocked")
        return LabProbeResult(
            status="ok", image_digest="" if self.fault == "probe_mismatch" else IMAGE
        )

    def boot(self, plan):
        self.calls.append("bootstrap")
        assert plan.healthchecks and plan.fixture_digest == FIXTURE
        if self.fault == "bootstrap":
            raise RuntimeError("lab not ready")

    def prepare(self, source: Path, work: Path) -> str:
        self.calls.append("prepare")
        shutil.copytree(source, work)
        return digest(b"snapshot before overlay")

    def instrument(self, work: Path, catalog_stage: Path, *, image_digest: str, owner: str):
        self.calls.append("instrument")
        assert catalog_stage.is_dir() and image_digest == IMAGE and owner != OWNER
        (work / "pom.xml").write_text("workspace-only change", encoding="utf-8")
        return ()

    def build(self, work: Path, stage: Path, spec: BuildSpec, mode: TrialMode) -> BuildEvidence:
        self.calls.append(f"build:{mode}")
        assert (spec.image_digest, spec.observed_class_major) == (IMAGE, 52)
        stage.mkdir()
        raw = f"jar:{mode}".encode()
        (stage / "app.jar").write_bytes(raw)
        assert ((work / "pom.xml").read_text(encoding="utf-8") == "workspace-only change") == (
            mode == "parallel"
        )
        return BuildEvidence(
            bundle=BuildBundle(key="a" * 64, sha=digest(raw) if self.fault != "jar" else "1" * 64),
            class_major=53 if self.fault == "actual_major" else 52,
            maven_version="3.9.9",
        )

    def trial(self, work, stage, run_id, owner, image, bundle, mode):
        self.calls.append(f"trial:{mode}")
        self.owners.append(owner)
        assert work.is_dir() and image == IMAGE and run_id == "run"
        assert digest((stage / "app.jar").read_bytes()) == bundle.sha
        if self.fault in ("trial", "trial_and_cleanup") and mode == "parallel":
            raise RunError("trial_failed")
        fixture = (
            "b" * 64
            if (self.fault == "unapproved" or (mode == "parallel" and self.fault == "mismatch"))
            else FIXTURE
        )
        observed_mode = "parallel" if self.fault == "mode" else mode
        return TrialEvidence(
            fixture_digest=fixture,
            observation=observation(observed_mode, valid=self.fault != "invalid"),
        )

    def cleanup(self, run_id: str, job: Path, owner: str) -> None:
        self.calls.append("cleanup")
        assert run_id == "run" and job.is_dir()
        if self.fault in ("cleanup", "trial_and_cleanup") and owner != OWNER:
            raise RunError("lease_unavailable")

    async def run(self, *, major: int = 52, flags: tuple[str, ...] = ()) -> M1aOutcome:
        deps = M1aDeps(
            probe=self.probe,
            bootstrap=partial(bootstrap_lab, executor=self.boot),
            prepare_workspace=self.prepare,
            instrument=self.instrument,
            build=self.build,
            run_trial=self.trial,
            cleanup=self.cleanup,
        )
        return await M1aRunner(self.store, deps).run(
            "run",
            self.root / "sources",
            owner=OWNER,
            image=TAG,
            image_digest=IMAGE,
            observed_class_major=major,
            observed_jvm_flags=flags,
            artifacts_dir=self.root / "artifacts",
            work_root=self.root / "work",
        )


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    suite = tmp_path / "sources"
    unit = suite / TASK
    app = unit / "group-buy-market-app"
    entry = app / "src/main/java/cn/bugstack/Application.java"
    entry.parent.mkdir(parents=True)
    entry.write_text("class Application {}", encoding="utf-8")
    (app / "pom.xml").write_text("<project/>", encoding="utf-8")
    (unit / "pom.xml").write_text(
        "<project><modules><module>group-buy-market-app</module></modules></project>",
        encoding="utf-8",
    )
    async with database(tmp_path / "state") as db:
        await Journal(db, "run").create(suite, "{}", "{}", 0, 0)
        yield Harness(tmp_path, WorkflowStore(db))


async def test_complete_offline(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    checked = []
    check = runner.check_stage_admittance

    def guard(profile, stage, requests, tokens, refs):
        checked.append(stage)
        assert (requests, tokens) == (0, 0)
        return check(profile, stage, requests, tokens, refs)

    monkeypatch.setattr(runner, "check_stage_admittance", guard)
    source = harness.root / "sources"
    original = tree(source)
    result = await harness.run()
    assert result.status == "done" and result.report.verdict == VerdictKind.NOT_REPRODUCED
    assert (
        harness.calls
        == (
            "probe bootstrap prepare build:serial trial:serial instrument "
            "build:parallel trial:parallel cleanup cleanup"
        ).split()
    )
    assert len(set(harness.owners)) == 2 and tree(source) == original
    report = result.report
    assert tuple(t.mode for t in report.trials) == ("serial_baseline", "parallel_trial")
    assert {t.fixture_digest for t in report.trials} == {FIXTURE}
    assert report.cleanup_state == "done" and report.java8_runtime_evidence is False
    assert (report.budget_summary.requests_used, report.budget_summary.tokens_used) == (0, 0)
    assert (report.budget_summary.max_requests, report.budget_summary.max_tokens) == (12, 40_000)
    assert result.recovery_limit in report.gaps and "M1b" in result.recovery_limit
    assert any("Bytecode 8 / runtime 17" in gap for gap in report.gaps)
    assert result.snapshot and result.snapshot.file_count == len(original)
    assert result.snapshot.maven_version == "3.9.9"
    quality = result.trace_quality
    assert quality and quality.complete and not quality.rapid_eligible
    assert "trace-quality.json" in {ref.ref for ref in report.trials[1].artifact_refs}

    rows = await harness.store.list_operations("run")
    assert {row.state for row in rows} == {"done"}
    assert Counter(row.kind for row in rows) == {
        "environment_bootstrap": 1,
        "build": 2,
        "worker_trial": 2,
        "fixture_reset": 2,
        "app_launch": 2,
        "cleanup": 2,
    }
    events = await harness.store.list_events("run")
    assert [event.seq for event in events] == list(range(1, len(events) + 1))
    cursor = events[len(events) // 2].seq
    assert await harness.store.list_events("run", after_seq=cursor) == events[cursor:]
    assert not await harness.store.list_events("run", after_seq=events[-1].seq)
    admissions = [ev for ev in events if ev.type == "stage_admittance"]
    assert checked == [BudgetStage(ev.stage) for ev in admissions]
    assert {ev.stage for ev in admissions} == set(
        "preflight environment build run rapid report cleanup".split()
    )
    for event in admissions:
        refs = json.loads(event.refs)
        assert event.status == "allow"
        assert all(
            refs[field] == 0
            for field in ("requests_used", "tokens_used", "max_requests", "max_tokens")
        )
    (task,) = await harness.store.list_tasks("run")
    assert task.status == "done" and task.checkpoint_ref == result.report_ref.sha256
    attempts = await harness.store.db.execute_fetchall(
        "SELECT status,artifact_ref FROM task_attempts WHERE attempt_id=?", (result.attempt_id,)
    )
    assert [tuple(row) for row in attempts] == [("done", result.report_ref.sha256)]

    folder = harness.root / "artifacts"
    manifest_text = get(folder, result.manifest_ref.sha256)
    assert all(
        (folder / name).read_text(encoding="utf-8") == manifest_text
        for name in ("artifact_manifest.json", "manifest.json")
    )
    manifest = ArtifactManifest.model_validate_json(manifest_text)
    assert len({entry.ref for entry in manifest.entries}) == len(manifest.entries)
    assert report.snapshot_sha256 in {entry.sha256 for entry in manifest.entries}
    for entry in manifest.entries:
        assert entry.sha256 == digest(await to_thread(Path(entry.path).read_bytes))
        assert Path(entry.path).parent == folder
    assert {r.result_ref for r in rows if r.result_ref} <= {e.sha256 for e in manifest.entries}
    report_text = get(folder, result.report_ref.sha256)
    assert (folder / "report.json").read_text(encoding="utf-8") == report_text
    assert WorkflowReport.model_validate_json(report_text) == report


@pytest.mark.parametrize(
    ("fault", "major", "flags", "code"),
    [
        ("docker", 52, (), "docker_daemon_unavailable"),
        ("", 61, ("-XX:MaxPermSize=128m",), "class_major_mismatch"),
        ("anonymous_block", 52, (), "capability_probe_blocked"),
        ("probe_mismatch", 52, (), "target_image_digest_mismatch"),
    ],
)
async def test_preflight_blocked(harness: Harness, fault, major, flags, code) -> None:
    harness.fault = fault
    result = await harness.run(major=major, flags=flags)
    assert result.status == "blocked" and result.report.verdict == VerdictKind.BLOCKED
    assert result.error_code.startswith(code)
    assert harness.calls == ["probe"]
    assert not await harness.store.list_operations("run")
    assert result.snapshot is None and not result.report.trials
    assert "not_captured" in get(harness.root / "artifacts", result.report.snapshot_sha256)
    events = await harness.store.list_events("run")
    assert ("preflight", "blocked") in {(e.type, e.status) for e in events}
    if flags:
        assert "unsupported_jvm_flag: MaxPermSize" in result.report.gaps


@pytest.mark.parametrize(
    ("fault", "status", "code"),
    [
        ("mismatch", "failed", "fixture_digest_mismatch"),
        ("unapproved", "failed", "fixture_digest_unapproved"),
        ("invalid", "failed", "trial_assertion_failed"),
        ("jar", "failed", "jar_changed"),
        ("actual_major", "failed", "built_class_major_mismatch"),
        ("mode", "failed", "trial_mode_mismatch"),
        ("trial", "failed", "trial_failed"),
        ("cleanup", "cleanup_pending", "cleanup_pending"),
        ("trial_and_cleanup", "cleanup_pending", "trial_failed"),
        ("bootstrap", "failed", "environment_bootstrap_failed"),
    ],
)
async def test_failure_evidence_and_cleanup(harness: Harness, fault, status, code) -> None:
    harness.fault = fault
    result = await harness.run()
    assert (result.status, result.error_code) == (status, code)
    assert harness.calls[-1] == "cleanup"
    rows = await harness.store.list_operations("run")
    if status == "cleanup_pending":
        assert result.report.cleanup_state == "cleanup_pending"
        assert {row.state for row in rows if row.kind == "cleanup"} == {"done", "cleanup_pending"}
    else:
        assert result.report.cleanup_state == "done" and code in result.report.gaps
    if fault in ("trial", "trial_and_cleanup", "mode"):
        assert [(r.kind, r.state) for r in rows].count(("worker_trial", "failed")) == 1
        assert {r.kind for r in rows if r.state == "unknown"} == {"fixture_reset", "app_launch"}
    if fault == "mismatch":
        assert len(result.report.trials) == 2
        assert result.report.trials[0].fixture_digest != result.report.trials[1].fixture_digest
    if fault == "bootstrap":
        assert harness.calls == ["probe", "bootstrap", "cleanup"]


async def test_bootstrap_replays_done(harness: Harness) -> None:
    plan = GroupBuySuiteAdapter().prepare_environment("run", OWNER)
    calls = []

    def executor(value):
        calls.append(value)
        return "verified"

    for _ in range(2):
        receipt = await bootstrap_lab(plan, harness.store, "run", TASK, executor=executor)
        assert receipt.state == "done" and receipt.result_ref == "verified"
    assert calls == [plan]
    (row,) = await harness.store.list_operations("run")
    assert row.op_id == receipt.op_id and row.finished_at
    assert (await harness.store.list_events("run"))[-1].type == "environment_bootstrap_replay"


def test_lab_executor_uses_only_existing_lab(monkeypatch: pytest.MonkeyPatch) -> None:
    plan = GroupBuySuiteAdapter().prepare_environment("run", OWNER)
    commands = []

    def call(args, **kwargs):
        assert kwargs["check"] is True and kwargs["timeout"] == 300
        commands.append(args[-1])

    monkeypatch.setattr(environment.subprocess, "run", call)
    environment._execute_lab(plan)
    environment._execute_lab(plan.model_copy(update={"bootstrap_required": False}))
    assert commands == [
        "from scripts.lab import bootstrap, check; bootstrap(); check()",
        "from scripts.lab import bootstrap, check; check()",
    ]


@pytest.mark.parametrize(
    ("daemon", "local", "code"),
    [
        ((1, ""), None, "docker_daemon_unavailable"),
        ((0, "windows"), None, "docker_linux_required"),
        ((0, "linux"), (1, ""), "target_image_unavailable"),
        ((0, "linux"), (0, ""), "target_image_digest_unavailable"),
        ((0, "linux"), (0, "sha256:" + "b" * 64), "target_image_digest_mismatch"),
        ((0, "linux"), (0, IMAGE), "docker_compose_unavailable"),
        ((0, "linux"), (0, IMAGE), None),
        (FileNotFoundError(), None, "docker_cli_missing"),
        (subprocess.TimeoutExpired("fake", 10), None, "docker_probe_timeout"),
        (OSError(), None, "docker_probe_unavailable"),
    ],
)
def test_read_only_capability_probe(monkeypatch: pytest.MonkeyPatch, daemon, local, code) -> None:
    def call(args, **kwargs):
        assert args[0] == "fake" and kwargs["timeout"] == 10
        if args[1] == "info":
            if isinstance(daemon, Exception):
                raise daemon
            return subprocess.CompletedProcess(args, *daemon)
        if args[1:] == ["compose", "version"]:
            return subprocess.CompletedProcess(args, int(code == "docker_compose_unavailable"), "")
        assert args[1:] == ["image", "inspect", "--format", "{{.Id}}", "--", TAG]
        assert local is not None
        return subprocess.CompletedProcess(args, *local)

    monkeypatch.setattr(environment.subprocess, "run", call)
    result = probe_capabilities(TAG, IMAGE, docker_cmd="fake")
    assert result.reasons == ((code,) if code else ())
    assert result.status == ("blocked" if code else "ok")
    assert result.image_digest == (None if code else IMAGE)


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        ("adapter", "build_blocked"),
        ("major", "built_class_major_mismatch"),
        ("jdk", "build_toolchain_unverified"),
        ("", None),
    ],
)
def test_production_build_wrapper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure, code
) -> None:
    fields = {"evidence_disclaimer": "", "java8_runtime_evidence": False}

    def build(work, stage, **kwargs):
        assert kwargs["image_digest"] == IMAGE
        if failure == "adapter":
            return BuildOutcome(status="blocked", reasons=("build_blocked",), **fields)
        with ZipFile(stage / "app.jar", "w") as jar:
            header = bytes.fromhex("cafebabe00000035" if failure == "major" else "cafebabe00000034")
            jar.writestr("BOOT-INF/classes/cn/bugstack/Application.class", header)
        return BuildOutcome(status="ok", bundle=BuildBundle(key=FIXTURE, sha=FIXTURE), **fields)

    monkeypatch.setattr(_execution.ADAPTER, "build", build)
    versions = "Apache Maven 3.9.9\nJava version: " + ("21" if failure == "jdk" else "17")
    monkeypatch.setattr(_execution.maven, "isolated", lambda *_: versions)
    spec = BuildSpec(
        image=TAG, image_digest=IMAGE, owner=OWNER, observed_class_major=52, observed_jvm_flags=()
    )
    if code:
        with pytest.raises(RunError, match=code):
            M1aDeps().build(tmp_path, tmp_path, spec, "serial")
    else:
        assert M1aDeps().build(tmp_path, tmp_path, spec, "serial").maven_version == "3.9.9"


def test_production_worker_uses_fixture_from_work_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fixture(path):
        assert path == tmp_path
        return FIXTURE

    monkeypatch.setattr(_execution.ADAPTER, "fixture_digest", fixture)
    monkeypatch.setattr(_execution.ADAPTER, "run_trial", lambda *_: observation("serial"))
    deps = M1aDeps()
    bundle = BuildBundle(key=FIXTURE, sha=FIXTURE)
    data = deps.run_trial(tmp_path, tmp_path, "run", OWNER, IMAGE, bundle, "serial")
    assert data.fixture_digest == FIXTURE and data.observation.verdict == "passed"
    assert isinstance(deps.now(), datetime) and deps.now().tzinfo is UTC


async def test_report_admission_denial_is_enforced(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    check = runner.check_stage_admittance

    def deny(profile, stage, requests, tokens, refs):
        return check(profile, stage, requests + int(stage is BudgetStage.REPORT), tokens, refs)

    monkeypatch.setattr(runner, "check_stage_admittance", deny)
    with pytest.raises(RunError, match="report_blocked"):
        await harness.run()
    assert harness.calls[-2:] == ["cleanup", "cleanup"]
    events = await harness.store.list_events("run")
    assert [(ev.type, ev.status) for ev in events[-2:]] == [
        ("stage_admittance", "blocked"),
        ("report_failed", "failed"),
    ]
    assert (await harness.store.list_tasks("run"))[0].status == "failed"
    assert "report.json" not in tree(harness.root / "artifacts")
