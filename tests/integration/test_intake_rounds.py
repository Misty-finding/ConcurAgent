import asyncio
import json

import httpx
import pytest

from concuragent.app.control import approve
from concuragent.app.intake_batch import advance_batch, parse_batch
from concuragent.app.intake_rounds import Planner
from concuragent.budget.remote import reconcile
from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.intake import Proposal
from concuragent.contracts.run import RunError
from concuragent.execution import worker
from concuragent.memory.facts import project_id
from concuragent.model.responses import Responses
from concuragent.reports.intake_batch import observation, render_batch, round_record
from concuragent.runtime import session
from concuragent.storage import intake as store
from concuragent.storage.db import database
from evals.intake import Arm, score_arm

MANUAL = Planner("manual", "https://offline.invalid", False)


def proposal(entry, line):
    return dict(
        schema_version=1,
        entry_id=entry,
        field="points:I",
        reason="test specific entry",
        citations=[{"start": 6, "end": 9}, {"start": line, "end": line}],
    )


def manifest(key="series", *, followup=True, turns=8, tokens=50000):
    item = dict(
        item_id="one",
        module="scorebook",
        target="Observe shared writes",
        field="points:I",
        tokens=tokens,
        turns=turns,
        seconds=600,
        phase="first",
        proposal=proposal("e1", 27),
    )
    if followup:
        item["followup"] = proposal("e2", 28)
    return parse_batch(
        json.dumps(dict(schema_version=1, batch_id=key, group="manual", items=[item])).encode()
    )


@pytest.fixture
def supervise(monkeypatch):
    async def local(home, log, key):
        await worker.process(home, key)

    monkeypatch.setattr(session, "supervise", local)


async def vote(home, row, answer="allow"):
    await approve(home, row["run_id"], row["approval"]["action_hash"], answer)


async def test_followup_idempotent_budget_and_fresh_approval(
    tmp_path, repo, local_tools, supervise
):
    batch = manifest()
    first = await advance_batch(tmp_path, repo, batch.batch_id, batch=batch, planner=MANUAL)
    initial = first["items"][0]["rounds"][0]
    assert initial["status"] == "waiting" and not local_tools.calls
    first_ticket = initial["approval"]["action_hash"]
    await vote(tmp_path, initial)
    middle = await advance_batch(tmp_path, repo, batch.batch_id, planner=MANUAL)
    initial, followup = middle["items"][0]["rounds"]
    assert initial["evidence"]["trials"][1]["disposition"] == "gap"
    assert followup["prior_ref"] == initial["evidence"]["result_ref"]
    assert followup["run_id"] != initial["run_id"] and followup["plan_ref"] != initial["plan_ref"]
    assert followup["deadline"] == initial["deadline"]
    assert (
        followup["usage"]["token_limit"]
        == initial["usage"]["token_limit"] - initial["usage"]["used"]
    )
    assert (
        followup["usage"]["turn_limit"]
        == initial["usage"]["turn_limit"] - initial["usage"]["turns"]
    )
    assert local_tools.calls == ["javac", "control", "capture", "HB"]
    with pytest.raises(RunError, match="approval_stale"):
        await approve(tmp_path, followup["run_id"], first_ticket, "allow")
    # Repeated delivery while waiting never starts a worker.
    assert await advance_batch(tmp_path, repo, batch.batch_id) == middle
    await vote(tmp_path, followup)
    final = await advance_batch(tmp_path, repo, batch.batch_id)
    assert final["effective"] == 1
    assert final["items"][0]["verdict"] == "confirmed"
    assert [r["round"] for r in final["items"][0]["rounds"]] == [1, 2]
    assert local_tools.calls == ["javac", "control", "capture", "HB"] * 2
    assert await advance_batch(tmp_path, repo, batch.batch_id) == final


async def test_concurrent_claim_and_post_creation_recovery(
    tmp_path,
    repo,
    local_tools,
    supervise,
    monkeypatch,
):
    batch = manifest(followup=False)
    pending = await advance_batch(tmp_path, repo, batch.batch_id, batch=batch, planner=MANUAL)
    await vote(tmp_path, pending["items"][0]["rounds"][0])
    await advance_batch(tmp_path, repo, batch.batch_id)
    project = project_id(repo)
    async with database(tmp_path) as db:
        _, (item,) = await store.list_items(db, project, batch.batch_id)
        (first,) = await store.rounds(db, item)
    prior = observation(item, await round_record(tmp_path, item, first))
    assert prior is not None
    manual = Proposal.model_validate_json(json.dumps(proposal("e2", 28)))
    config = AgentSpec.model_validate_json(first.request).model_copy(
        update={
            "intake_skip": "e1",
            "intake_previous": prior.result_ref,
            "intake_manual": manual,
        }
    )

    async def claim(spec):
        async with database(tmp_path) as db:
            return await store.reserve_round(db, item, 2, spec, prior)

    left, right = await asyncio.gather(claim(config), claim(config))
    assert left == right
    changed = config.model_copy(update={"prompt": "different"})
    with pytest.raises(RunError, match="intake_round_conflict"):
        await claim(changed)

    original = store.bind_run

    async def crash(db, item, slot, run):
        if slot.number == 2:
            raise RuntimeError("simulated process exit after Run creation")
        await original(db, item, slot, run)

    monkeypatch.setattr(store, "bind_run", crash)
    with pytest.raises(RuntimeError, match="simulated process exit"):
        await advance_batch(tmp_path, repo, batch.batch_id)
    async with database(tmp_path) as db:
        seen = await db.execute_fetchall(
            "SELECT run_id FROM agent_runs WHERE client_key=?", (left.client_key,)
        )
        assert len(list(seen)) == 1
        found = seen[0]["run_id"]
    monkeypatch.setattr(store, "bind_run", original)
    recovered = await advance_batch(tmp_path, repo, batch.batch_id)
    assert recovered["items"][0]["rounds"][1]["run_id"] == found
    assert local_tools.calls.count("capture") == 1


@pytest.mark.parametrize(
    ("mode", "turns", "cancelled", "expected"),
    [
        ("truncated", 8, False, "invalid"),
        ("engine_missing", 8, False, "not_covered"),
        ("capture_interrupted", 8, False, "reconcile"),
        ("plain", 3, False, "not_covered"),
        ("plain", 8, True, "not_started"),
    ],
)
async def test_no_second_round_from_bad_evidence_or_budget(
    tmp_path,
    repo,
    local_tools,
    supervise,
    mode,
    turns,
    cancelled,
    expected,
):
    local_tools.mode = mode
    batch = manifest(turns=turns)
    pre = await advance_batch(tmp_path, repo, batch.batch_id, batch=batch, planner=MANUAL)
    if cancelled:
        async with database(tmp_path) as db:
            await store.cancel_batch(db, project_id(repo), batch.batch_id)
    else:
        await vote(tmp_path, pre["items"][0]["rounds"][0])
    result = await advance_batch(tmp_path, repo, batch.batch_id)
    assert len(result["items"][0]["rounds"]) == 1
    assert result["items"][0]["state"] == expected
    assert local_tools.calls.count("capture") == (0 if cancelled else 1)


@pytest.mark.parametrize("group", ["script", "agent"])
async def test_script_and_agent_obey_same_followup_gate(
    tmp_path,
    repo,
    local_tools,
    supervise,
    group,
):
    raw = json.loads(manifest().model_dump_json(exclude_none=True))
    raw["group"] = group
    del raw["items"][0]["proposal"], raw["items"][0]["followup"]
    batch = parse_batch(json.dumps(raw).encode())
    calls = []

    def fixed(request):
        packet = json.loads(request.content)
        state = json.loads(packet["input"][0]["content"][0]["text"])
        intake = state["intake"]
        calls.append(intake)
        n = len(calls)
        if n > 2:
            assert intake["previous_gap"] == {"entry_id": "e1", "reason": "target_not_covered"}
            assert "e1" not in {entry["entry_id"] for entry in intake["entries"]}
        if n % 2 == 1:
            name, args = "read", {"path": state["files"][0]}
        else:
            want = proposal("e1", 27) if n == 2 else proposal("e2", 28)
            name, args = "experiment", {"hypothesis": "bounded test", "proposal": want}
        return httpx.Response(
            200,
            json={
                "output": [
                    {
                        "type": "function_call",
                        "name": name,
                        "call_id": f"fixed_{n}",
                        "arguments": json.dumps(args),
                    }
                ],
                "usage": {"input_tokens": 80, "output_tokens": 20},
            },
        )

    provider = Responses(httpx.MockTransport(fixed))
    model_url = "http://localhost:12345/v1" if group == "agent" else "https://offline.invalid"
    setup = Planner("fixed", model_url, False)
    early = await advance_batch(
        tmp_path, repo, batch.batch_id, batch=batch, planner=setup, provider=provider
    )
    (first,) = early["items"][0]["rounds"]
    assert first["approval"]["intake"]["proposal"]["entry_id"] == "e1"
    assert not local_tools.calls
    await vote(tmp_path, first)
    mid = await advance_batch(tmp_path, repo, batch.batch_id, provider=provider)
    _, second = mid["items"][0]["rounds"]
    assert second["approval"]["intake"]["proposal"]["entry_id"] == "e2"
    assert local_tools.calls.count("capture") == 1
    assert len(calls) == (4 if group == "agent" else 0)
    await vote(tmp_path, second, "deny")
    final = await advance_batch(tmp_path, repo, batch.batch_id, provider=provider)
    assert final["items"][0]["state"] == "denied"
    assert final["items"][0]["rounds"][0]["evidence"] is not None
    assert local_tools.calls.count("capture") == 1


async def test_interrupted_model_call_stays_unknown_and_is_never_resent(
    tmp_path,
    repo,
    local_tools,
):
    raw = json.loads(manifest().model_dump_json(exclude_none=True))
    raw["group"] = "agent"
    del raw["items"][0]["proposal"], raw["items"][0]["followup"]
    batch = parse_batch(json.dumps(raw).encode())
    requests = []

    def interrupt(request):
        requests.append(request.headers["X-Client-Request-Id"])
        raise httpx.ReadError("synthetic disconnect", request=request)

    provider = Responses(httpx.MockTransport(interrupt))
    launched = await advance_batch(
        tmp_path,
        repo,
        batch.batch_id,
        batch=batch,
        planner=Planner("fixed", "http://localhost:12345/v1", False),
        provider=provider,
    )
    item = launched["items"][0]
    assert item["state"] == "reconcile"
    assert item["rounds"][0]["usage"]["unknown"] > 0
    assert len(item["rounds"]) == len(requests) == 1
    assert await advance_batch(tmp_path, repo, batch.batch_id, provider=provider) == launched
    async with database(tmp_path) as db:
        await reconcile(db, requests[0], 77)
    result = await advance_batch(tmp_path, repo, batch.batch_id, provider=provider)
    item = result["items"][0]
    assert item["state"] == "blocked" and len(item["rounds"]) == len(requests) == 1
    assert item["rounds"][0]["usage"]["used"] == 77
    assert not local_tools.calls


async def test_same_entry_in_manual_override_cannot_reserve_second_round(
    tmp_path,
    repo,
    local_tools,
    supervise,
):
    batch = manifest(followup=False)
    early = await advance_batch(tmp_path, repo, batch.batch_id, batch=batch, planner=MANUAL)
    await vote(tmp_path, early["items"][0]["rounds"][0])
    old = Proposal.model_validate_json(json.dumps(proposal("e1", 27)))
    failed = await advance_batch(tmp_path, repo, batch.batch_id, followup=("one", old))
    item = failed["items"][0]
    assert item["reason"] == "outside_intake_target"
    assert len(item["rounds"]) == local_tools.calls.count("capture") == 1
    new = Proposal.model_validate_json(json.dumps(proposal("e2", 28)))
    ready = await advance_batch(tmp_path, repo, batch.batch_id, followup=("one", new))
    assert ready["items"][0]["state"] == "waiting"
    assert len(ready["items"][0]["rounds"]) == 2 and local_tools.calls.count("capture") == 1


@pytest.mark.parametrize("loss", ["before_approval", "before_worker", "after_second_round"])
async def test_followup_requires_first_round_originals_at_execution_and_replay(
    tmp_path,
    repo,
    local_tools,
    supervise,
    monkeypatch,
    loss,
):
    batch = manifest()
    key = batch.batch_id
    started = await advance_batch(tmp_path, repo, key, batch=batch, planner=MANUAL)
    await vote(tmp_path, started["items"][0]["rounds"][0])
    ready = await advance_batch(tmp_path, repo, key)
    first, second = ready["items"][0]["rounds"]
    path = tmp_path / "runs" / first["run_id"] / "objects" / first["evidence"]["result_ref"]
    original = path.read_bytes()
    if loss == "before_worker":

        async def lose_after_job_is_queued(home, log, job_id):
            path.unlink()
            with pytest.raises(RunError, match="intake_previous_unverified"):
                await worker.process(home, job_id)
            raise RunError("worker_interrupted")

        monkeypatch.setattr(session, "supervise", lose_after_job_is_queued)
    elif loss == "before_approval":
        path.unlink()
    await vote(tmp_path, second)
    if loss == "before_approval":
        with pytest.raises(RunError, match="intake_previous_unverified"):
            await session.execute(tmp_path, second["run_id"])
    view = await advance_batch(tmp_path, repo, key)
    if loss == "after_second_round":
        assert view["effective"] == 1
        path.unlink()
    report = await render_batch(tmp_path, project_id(repo), key)
    assert report["counts"] == {"reconcile": 1} and report["effective"] == 0
    item = report["items"][0]
    assert item["reason"] == "intake_previous_unverified: missing_artifact"
    assert item["rounds"][0]["reason"] == "missing_artifact"
    assert item["rounds"][1]["dependency_error"] == "missing_artifact"
    assert local_tools.calls.count("capture") == (2 if loss == "after_second_round" else 1)
    arm = Arm(group="manual", batch_id=key, timing=())
    assert score_arm(report, arm, {}, "synthetic")["overall"]["effective"] == 0
    if loss == "before_approval":
        assert not item["rounds"][1]["jobs"]
        path.write_bytes(original)
        restored = await advance_batch(tmp_path, repo, key)
        assert restored["effective"] == 1
        assert restored["items"][0]["rounds"][1]["run_id"] == second["run_id"]
        assert local_tools.calls.count("capture") == 2


async def test_engine_cleanup_failure_remains_reconcile(tmp_path, repo, local_tools, supervise):
    batch = manifest(followup=False)
    raw = json.loads(batch.model_dump_json(exclude_none=True))
    raw["items"][0]["proposal"] = proposal("e2", 28)
    batch = parse_batch(json.dumps(raw).encode())
    local_tools.mode = "engine_cleanup"
    early = await advance_batch(tmp_path, repo, batch.batch_id, batch=batch, planner=MANUAL)
    await vote(tmp_path, early["items"][0]["rounds"][0])
    result = await advance_batch(tmp_path, repo, batch.batch_id)
    assert result["effective"] == 0 and result["counts"] == {"reconcile": 1}
    (item,) = result["items"]
    assert item["action"] == "reconcile"
    (run,) = item["rounds"]
    assert run["evidence"]["reason"] == "engine_cleanup_unverified"
    assert local_tools.calls == ["javac", "control", "capture", "HB"]
    assert await advance_batch(tmp_path, repo, batch.batch_id) == result
    assert local_tools.calls.count("HB") == 1
