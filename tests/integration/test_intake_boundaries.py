"""Offline coverage of CLI, toolchain, and interrupted-attempt boundaries."""

import argparse
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from concuragent.app import intake as command
from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.intake import plan, registry, review, runner
from concuragent.domains.concurrency.intake.contracts import Citation, Proposal, Scope
from concuragent.domains.concurrency.intake.evidence import JobProfile, Toolchain
from concuragent.domains.concurrency.intake.receipts import classify
from concuragent.storage.artifacts import digest

SAMPLE = Proposal(
    schema_version=1,
    entry_id="t01",
    field="value:I",
    citations=(Citation(start=8, end=11), Citation(start=47, end=50)),
    reason="Two tasks share one instance",
)


def arguments(repo, *extra):
    p = argparse.ArgumentParser()
    command.register(p)
    return p.parse_args(
        [
            "jvm-demo",
            "--root",
            str(repo),
            "--target",
            "test shared updates",
            "--tokens",
            "30000",
            "--turns",
            "4",
            "--plan-only",
            *extra,
        ]
    )


@pytest.mark.parametrize("mode", ["manual", "extra", "oversize", "conflict", "missing_model"])
async def test_cli_input_boundary(tmp_path, repo, monkeypatch, mode):
    proposal = tmp_path / "proposal.json"
    if mode == "missing_model":
        monkeypatch.setattr(command, "profile", lambda _: ("http://localhost:1234/v1", None))
        with pytest.raises(RunError, match="explicit_model_budget_required"):
            await command.launch(tmp_path, arguments(repo))
        return
    data = SAMPLE.model_dump(mode="json")
    if mode == "extra":
        data["scope"] = {"run_id": "untrusted"}
    proposal.write_text(" " * 16385 if mode == "oversize" else json.dumps(data), encoding="utf-8")
    args = ["--proposal", str(proposal)]
    if mode == "conflict":
        args += ["--model", "prohibited-alongside-manual"]
    if mode == "manual":
        result = await command.launch(tmp_path, arguments(repo, *args))
        assert (result["status"], result["mode"], result["real_requests"]) == ("waiting", "demo", 0)
        assert result["approval"]["intake"]["proposal"] == data
    else:
        expected = {
            "extra": "invalid_proposal",
            "oversize": "proposal_too_large",
            "conflict": "manual_proposal_conflict",
        }[mode]
        with pytest.raises(RunError, match=expected):
            await command.launch(tmp_path, arguments(repo, *args))


async def test_cli_model_mode_creates_registered_copy(tmp_path, repo, monkeypatch):
    called = []

    async def offline_only(home, run_id):
        called.append((home, run_id))

    monkeypatch.setattr(command, "execute", offline_only)
    monkeypatch.setattr(command, "profile", lambda _: ("http://localhost:1234/v1", "fixed"))
    result = await command.launch(tmp_path, arguments(repo))
    assert called == [(tmp_path, result["run_id"])]
    work = Path(result["workspace"])
    assert await asyncio.to_thread(lambda: sorted(p.name for p in work.iterdir())) == [
        "ThreadCase.java"
    ]
    assert result["real_requests"] == 0


def test_toolchain_needs_both_local_assets(tmp_path, monkeypatch):
    jar = tmp_path / "agent.jar"
    monkeypatch.setattr(registry.tools, "AGENT", jar)
    monkeypatch.setattr(registry.tools, "engine", lambda _: "")
    with pytest.raises(RunError, match="agent_missing"):
        registry.current_toolchain()
    jar.write_bytes(b"sealed fake jar")
    with pytest.raises(RunError, match="engine_missing"):
        registry.current_toolchain()
    image = "sha256:" + "d" * 64
    monkeypatch.setattr(registry.tools, "engine", lambda _: "e" * 64)
    monkeypatch.setattr(registry, "profile", lambda mode: SimpleNamespace(image=image))
    toolchain = registry.current_toolchain()
    assert (toolchain.image, toolchain.agent, toolchain.engine) == (
        image,
        digest(jar.read_bytes()),
        "e" * 64,
    )


def test_only_pinned_registration_and_source_are_accepted(tmp_path, repo):
    record, relative, ref = registry.REGISTRY["jvm-demo"]
    record_path = tmp_path / record
    record_path.parent.mkdir(parents=True)
    record_path.write_bytes((repo / record).read_bytes())
    with pytest.raises(RunError, match="module_material_missing"):
        registry.registration(tmp_path, ref)
    source_path = tmp_path / relative
    source_path.parent.mkdir(parents=True)
    source_path.write_text("class ThreadCase {}", encoding="utf-8")
    with pytest.raises(RunError, match="source_drift"):
        registry.registration(tmp_path, ref)
    with pytest.raises(RunError, match="unregistered_module"):
        registry.registration(tmp_path, "9" * 64)
    module, _ = registry.registration(repo, ref)
    with pytest.raises(RunError, match="unregistered_module"):
        registry.verify_registration(module.model_copy(update={"module_id": "foreign"}))


@pytest.fixture
def pair_inputs(tmp_path, repo, local_tools):
    folder = tmp_path / ("1" * 32)
    module, ref = registry.prepare(repo, folder, registry.REGISTRY["jvm-demo"][2], False)
    scope = plan.load(folder / "objects", ref, Scope)
    chain = plan.load(folder / "objects", scope.toolchain_ref, Toolchain)
    frozen = plan.freeze(folder, scope, module, SAMPLE)
    job = folder / "jobs" / ("2" * 32)
    job.mkdir(parents=True)
    return folder, job, JobProfile(schema_version=1, scope=scope, plan_ref=frozen), module, chain


@pytest.mark.parametrize("extra_class", [False, True])
def test_build_command_has_one_input_and_one_output(tmp_path, repo, monkeypatch, extra_class):
    module, source = registry.registration(repo, registry.REGISTRY["jvm-demo"][2])
    chain = Toolchain(schema_version=1, image="sha256:" + "d" * 64, agent="e" * 64, engine="f" * 64)

    def javac(stage, image, owner, name, *args, build):
        assert name == "javac" and build and image == chain.image
        assert args == (
            "-proc:none",
            "-encoding",
            "UTF-8",
            "--release",
            "17",
            "-g",
            "-d",
            "classes",
            "ThreadCase.java",
        )
        assert (stage / module.source).read_bytes() == source
        target = stage / "classes" / "sample"
        target.mkdir()
        (target / "ThreadCase.class").write_bytes(b"bytecode substitute")
        if extra_class:
            (target / "Unexpected.class").touch()

    monkeypatch.setattr(runner.backend, "java", javac)
    if extra_class:
        with pytest.raises(RunError, match="unsupported_class_layout"):
            runner.compile_sample(tmp_path, source, module, chain, "3" * 32)
    else:
        assert (
            runner.compile_sample(tmp_path, source, module, chain, "3" * 32)
            == b"bytecode substitute"
        )


@pytest.mark.parametrize("fails", [False, True])
def test_cleanup_checks_owner_even_after_cancellation(tmp_path, monkeypatch, fails):
    def reap(stage, owner):
        assert stage == tmp_path and owner == "3" * 32
        assert runner.backend.checkpoint.get() is None
        if fails:
            raise RunError("daemon_unavailable")

    monkeypatch.setattr(runner, "reap", reap)

    def stop():
        pytest.fail("cleanup must survive the run cancellation checkpoint")

    token = runner.backend.checkpoint.set(stop)
    try:
        assert runner.cleanup_stage(tmp_path, "3" * 32) == ("failed" if fails else "done")
        assert runner.backend.checkpoint.get() is stop
    finally:
        runner.backend.checkpoint.reset(token)


@pytest.mark.parametrize(
    "mode", ["interrupted", "different_ref", "orphan", "compile", "bad_class", "drift"]
)
def test_failed_or_interrupted_pair_cannot_run_twice(pair_inputs, local_tools, monkeypatch, mode):
    folder, job, profile, module, chain = pair_inputs
    marker, saved = job / "intake-pair.started", job / "intake-pair.json"
    if mode == "different_ref":
        marker.write_text("d" * 64, encoding="ascii")
    elif mode == "orphan":
        saved.write_text("{}", encoding="ascii")
    elif mode == "interrupted":
        marker.write_text(profile.plan_ref, encoding="ascii")
        frozen = plan.load_frozen(folder, profile.scope, profile.plan_ref)
        receipt = runner.initial(profile, job, frozen, "control").model_copy(
            update={"execution": "unknown", "cleanup": "pending", "reason": "worker_interrupted"}
        )
        runner.persist(job, receipt)
    elif mode == "drift":
        monkeypatch.setattr(
            registry, "current_toolchain", lambda: chain.model_copy(update={"agent": "c" * 64})
        )
    elif mode == "bad_class":
        monkeypatch.setattr(runner, "compile_sample", lambda *args: b"short")
    else:

        def fail(*args):
            raise RunError("compiler_unavailable")

        monkeypatch.setattr(runner, "compile_sample", fail)

    if mode in ("different_ref", "orphan"):
        with pytest.raises(RunError, match="attempt_mismatch"):
            runner.run_pair(folder, job, profile.plan_ref, profile.scope, lambda: None)
    else:
        pair = runner.run_pair(folder, job, profile.plan_ref, profile.scope, lambda: None)
        details = review.inspect_pair(folder, profile, job.name, pair)
        assert details["verdict"] == "inconclusive"
        assert pair.receipts[0].execution == ("unknown" if mode == "interrupted" else "not_started")
        if mode == "interrupted":
            assert not saved.exists()
            assert all(classify(r) == "reconcile" for r in pair.receipts)
        if mode == "drift":
            assert pair.receipts[0].reason == "toolchain_drift"
        assert runner.run_pair(folder, job, profile.plan_ref, profile.scope, lambda: None) == pair
    assert not local_tools.calls
