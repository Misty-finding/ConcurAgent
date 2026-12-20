import pytest

from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.intake import plan, registry, review, runner
from concuragent.domains.concurrency.intake.contracts import Citation, Proposal, Scope
from concuragent.domains.concurrency.intake.evidence import JobProfile, RawAttempt
from concuragent.storage.artifacts import put


@pytest.mark.parametrize(
    ("module_id", "entry", "field", "mode", "verdict", "disposition"),
    [
        ("jvm-demo", "t01", "value:I", "plain", "confirmed", "review"),
        ("jvm-demo", "t02", "value:I", "plain", "not_reproduced", "review"),
        ("scorebook", "e1", "points:I", "plain", "inconclusive", "gap"),
        ("scorebook", "e2", "points:I", "plain", "confirmed", "review"),
        ("scorebook", "e3", "points:I", "plain", "not_reproduced", "review"),
        ("scorebook", "e4", "points:I", "plain", "inconclusive", "gap"),
        ("scorebook", "e2", "points:I", "class", "inconclusive", "handoff"),
        ("scorebook", "e2", "points:I", "truncated", "inconclusive", "handoff"),
        ("scorebook", "e2", "points:I", "missing", "inconclusive", "handoff"),
        ("scorebook", "e3", "points:I", "missing_monitor", "inconclusive", "handoff"),
        ("scorebook", "e2", "points:I", "cleanup", "inconclusive", "handoff"),
        ("scorebook", "e2", "points:I", "capture_interrupted", "inconclusive", "reconcile"),
        ("scorebook", "e2", "points:I", "unsupported_event", "inconclusive", "handoff"),
        ("scorebook", "e2", "points:I", "encoding", "inconclusive", "handoff"),
        ("scorebook", "e2", "points:I", "engine_missing", "inconclusive", "review"),
        ("scorebook", "e2", "points:I", "engine_invalid", "inconclusive", "review"),
        ("scorebook", "e2", "points:I", "engine_disagrees", "candidate", "review"),
        ("scorebook", "e2", "points:I", "engine_cleanup", "inconclusive", "review"),
    ],
)
def test_pair_and_read_only_replay(
    tmp_path,
    repo,
    local_tools,
    monkeypatch,
    module_id,
    entry,
    field,
    mode,
    verdict,
    disposition,
):
    local_tools.mode = mode
    folder = tmp_path / ("1" * 32)
    module, scope_ref = registry.prepare(repo, folder, registry.REGISTRY[module_id][2], False)
    scope = plan.load(folder / "objects", scope_ref, Scope)
    proposal = Proposal(
        schema_version=1,
        entry_id=entry,
        field=field,
        citations=(Citation(start=1, end=5),),
        reason="test pair",
    )
    ref = plan.freeze(folder, scope, module, proposal)
    profile = JobProfile(schema_version=1, scope=scope, plan_ref=ref)
    job = folder / "jobs" / ("2" * 32)
    job.mkdir(parents=True)
    result = runner.run_pair(folder, job, ref, scope, lambda: None)
    assert local_tools.calls[:2] == ["javac", "control"]

    def no_tools(*args, **kwargs):
        pytest.fail("A replay must never call tools")

    monkeypatch.setattr(runner.tools, "analyze", no_tools)
    monkeypatch.setattr(runner.tools, "isolated", no_tools)
    state = review.inspect_pair(folder, profile, job.name, result)
    assert state["verdict"] == verdict
    assert state["trials"][1]["disposition"] == disposition
    if mode == "engine_cleanup":
        assert not state["cleanup"] and state["reason"] == "engine_cleanup_unverified"
    if mode == "capture_interrupted":
        assert state["trials"][1]["execution"] == "unknown"
    if mode in (
        "class",
        "missing",
        "truncated",
        "missing_monitor",
        "unsupported_event",
        "encoding",
    ):
        assert state["trials"][1]["execution"] == "returned"
        assert state["trials"][1]["raw_ref"]
    if verdict == "confirmed":
        assert len(state["witness"]) == 2
        assert len({r["thread_id"] for r in state["witness"]}) == 2
    if mode == "cleanup":
        assert state["trials"][0]["disposition"] == "reconcile"
    assert runner.run_pair(folder, job, ref, scope, no_tools) == result
    with pytest.raises(RunError, match="scope_mismatch"):
        runner.run_pair(folder, job, ref, scope.model_copy(update={"run_id": "3" * 32}), no_tools)
    if result.engine:
        projection = put(folder / "objects", "a different valid object")
        mismatch = result.model_copy(
            update={"engine": result.engine.model_copy(update={"projection_ref": projection})}
        )
        with pytest.raises(RunError, match="wrong_projection"):
            review.inspect_pair(folder, profile, job.name, mismatch)
    if state["trials"][1]["raw_ref"]:
        objects = folder / "objects"
        receipt = result.receipts[1]
        raw = plan.load(objects, receipt.raw_ref, RawAttempt)
        foreign = raw.model_copy(update={"attempt_id": "4" * 32})
        duplicate = result.model_copy(
            update={
                "receipts": (
                    result.receipts[0],
                    receipt.model_copy(update={"raw_ref": put(objects, plan.canonical(foreign))}),
                )
            }
        )
        with pytest.raises(RunError, match="attempt_mismatch"):
            review.inspect_pair(folder, profile, job.name, duplicate)
        (objects / receipt.raw_ref).unlink()
        with pytest.raises(RunError, match="missing_artifact"):
            review.inspect_pair(folder, profile, job.name, result)
