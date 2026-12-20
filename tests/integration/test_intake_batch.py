import argparse
import json

import pytest

from concuragent.app.control import approve
from concuragent.app.intake_batch import Planner, advance_batch, launch, parse_batch
from concuragent.contracts.run import RunError
from concuragent.execution import worker
from concuragent.memory.facts import project_id
from concuragent.reports.intake_batch import markdown, render_batch
from concuragent.runtime import session
from concuragent.storage import intake as store
from concuragent.storage.artifacts import digest
from concuragent.storage.db import database
from concuragent.storage.lock import writer


def make_item(key, entry="e2", line=28, field="points:I"):
    return dict(
        item_id=key,
        module="scorebook",
        target="shared updates",
        field=field,
        tokens=50000,
        turns=8,
        seconds=300,
        phase="first",
        proposal=dict(
            schema_version=1,
            entry_id=entry,
            field=field,
            reason="manual test",
            citations=[{"start": 6, "end": 9}, {"start": line, "end": line}],
        ),
    )


def make_batch(*items):
    return dict(schema_version=1, batch_id="many", group="manual", items=items)


@pytest.mark.parametrize(
    "damaged",
    [
        make_batch(make_item("a"), make_item("a")),
        make_batch(make_item("a") | {"command": "javac"}),
        make_batch(make_item("a") | {"module": "outside"}),
        make_batch(make_item("a") | {"tokens": True}),
        make_batch(make_item("a") | {"target": " "}),
        make_batch(make_item("a") | {"proposal": None}),
        make_batch(make_item("a")) | {"endpoint": "https://example.invalid"},
    ],
)
def test_batch_manifest_rejects_undeclared_inputs(damaged):
    with pytest.raises(RunError, match="invalid_intake_manifest"):
        parse_batch(json.dumps(damaged).encode())


async def test_ordered_mixed_batch_and_read_only_replay(
    tmp_path,
    repo,
    monkeypatch,
    local_tools,
):
    manifest = make_batch(
        make_item("blocked", field="localVariable:I"),
        make_item("complete"),
        make_item("truncated"),
        make_item("gap", "e1", 27),
        make_item("unknown"),
        make_item("waiting"),
    )
    batch = parse_batch(json.dumps(manifest).encode())
    setup = Planner("fixed", "https://offline.invalid", False)
    started = await advance_batch(tmp_path, repo, "many", batch=batch, planner=setup)
    assert [r["item_id"] for r in started["items"]] == [
        "blocked",
        "complete",
        "truncated",
        "gap",
        "unknown",
        "waiting",
    ]
    assert started["items"][0]["state"] == "blocked"
    assert started["counts"] == {"blocked": 1, "waiting": 5}
    assert not local_tools.calls
    kinds = {}
    for row, mode in zip(
        started["items"][1:-1], ("plain", "truncated", "plain", "capture_interrupted"), strict=True
    ):
        (run,) = row["rounds"]
        kinds[run["run_id"]] = mode
        await approve(tmp_path, run["run_id"], run["approval"]["action_hash"], "allow")
    dispatched = []

    async def supervisor(home, log, job_id):
        dispatched.append(log.id)
        local_tools.mode = kinds[log.id]
        await worker.process(home, job_id)

    monkeypatch.setattr(session, "supervise", supervisor)
    result = await advance_batch(tmp_path, repo, "many")
    assert dispatched == list(kinds)
    assert result["total"] == 6
    assert result["effective"] == 1
    assert result["counts"] == dict(
        blocked=1, effective=1, invalid=1, not_covered=1, reconcile=1, waiting=1
    )
    good = result["items"][1]["rounds"][0]
    assert good["evidence"]["result_ref"] and good["evidence"]["witness"]
    assert good["machine_ms"] >= 0 and good["wait_ms"] >= 0
    assert "有效完成 1/6" in markdown(result)
    assert good["evidence"]["result_ref"] in markdown(result)

    async def no_supervisor(*args):
        pytest.fail("read-only replay dispatched work")

    monkeypatch.setattr(session, "supervise", no_supervisor)
    project = project_id(repo)
    assert await render_batch(tmp_path, project, "many") == result
    assert await advance_batch(tmp_path, repo, "many", batch=batch) == result
    with pytest.raises(RunError, match="unknown_intake_batch"):
        await render_batch(tmp_path, "other", "many")
    changed = parse_batch(json.dumps(make_batch(make_item("different"))).encode())
    with pytest.raises(RunError, match="intake_batch_conflict"):
        await advance_batch(tmp_path, repo, "many", batch=changed)
    async with database(tmp_path) as db:
        await store.cancel_batch(db, project, "many")
    cancelled = await advance_batch(tmp_path, repo, "many")
    assert cancelled["cancelled"] and cancelled["effective"] == 1
    assert cancelled["items"][-1]["state"] == "not_started"
    assert cancelled["items"][-1]["rounds"][0]["vote"]["decision"] == "deny"
    assert dispatched == list(kinds)


async def test_missing_planner_is_reported_before_any_run(tmp_path, repo):
    batch = parse_batch(json.dumps(make_batch(make_item("one"))).encode())
    result = await advance_batch(tmp_path, repo, batch.batch_id, batch=batch)
    assert result["items"][0]["state"] == "blocked"
    assert result["items"][0]["reason"] == "missing_intake_planner"
    assert result["items"][0]["rounds"] == []
    retry = await advance_batch(
        tmp_path, repo, batch.batch_id, planner=Planner("manual", "https://offline.invalid", True)
    )
    assert retry["items"][0]["state"] == "waiting"
    assert retry["items"][0]["rounds"][0]["approval"]["action_hash"] in markdown(retry)


async def test_cancel_revokes_pending_vote_even_with_batch_lock(tmp_path, repo, local_tools):
    batch = parse_batch(json.dumps(make_batch(make_item("one"))).encode())
    before = await advance_batch(
        tmp_path,
        repo,
        batch.batch_id,
        batch=batch,
        planner=Planner("fixed", "https://offline.invalid", False),
    )
    (run,) = before["items"][0]["rounds"]
    folder = tmp_path / "intake-batches" / digest(f"{project_id(repo)}/{batch.batch_id}".encode())
    args = argparse.Namespace(action="cancel", key=batch.batch_id, root=repo, json=True)
    with writer(folder):
        cancelled = await launch(tmp_path, args)
    assert cancelled["cancelled"] and cancelled["items"][0]["state"] == "not_started"
    with pytest.raises(RunError, match="approval_stale"):
        await approve(tmp_path, run["run_id"], run["approval"]["action_hash"], "allow")
    after = await advance_batch(tmp_path, repo, batch.batch_id)
    assert after["items"][0]["rounds"][0]["status"] == "cancelled" and not local_tools.calls


async def test_queued_job_resumes_before_later_approved_items(
    tmp_path, repo, local_tools, monkeypatch
):
    batch = parse_batch(json.dumps(make_batch(make_item("one"), make_item("two"))).encode())
    started = await advance_batch(
        tmp_path,
        repo,
        batch.batch_id,
        batch=batch,
        planner=Planner("manual", "https://offline.invalid", False),
    )
    expected_order = []
    for item in started["items"]:
        (run,) = item["rounds"]
        expected_order.append(run["run_id"])
        await approve(tmp_path, run["run_id"], run["approval"]["action_hash"], "allow")

    async def crash(*args):
        raise RunError("worker_interrupted")

    monkeypatch.setattr(session, "supervise", crash)
    mid = await advance_batch(tmp_path, repo, batch.batch_id)
    assert mid["counts"] == {"reconcile": 1, "approved": 1}
    assert not local_tools.calls and not mid["items"][1]["rounds"][0]["jobs"]
    dispatched = []

    async def finish(home, log, key):
        dispatched.append(log.id)
        await worker.process(home, key)

    monkeypatch.setattr(session, "supervise", finish)
    final = await advance_batch(tmp_path, repo, batch.batch_id)
    assert final["counts"] == {"effective": 2}
    assert dispatched == expected_order and local_tools.calls.count("capture") == 2


async def test_cancelled_batch_signs_finished_receipt_without_resending(
    tmp_path,
    repo,
    local_tools,
    monkeypatch,
):
    batch = parse_batch(json.dumps(make_batch(make_item("one"))).encode())
    started = await advance_batch(
        tmp_path,
        repo,
        batch.batch_id,
        batch=batch,
        planner=Planner("manual", "https://offline.invalid", False),
    )
    (run,) = started["items"][0]["rounds"]
    await approve(tmp_path, run["run_id"], run["approval"]["action_hash"], "allow")

    async def interrupt_after_worker(home, log, key):
        await worker.process(home, key)
        raise RunError("worker_interrupted")

    monkeypatch.setattr(session, "supervise", interrupt_after_worker)
    mid = await advance_batch(tmp_path, repo, batch.batch_id)
    (waiting,) = mid["items"][0]["rounds"]
    assert mid["counts"] == {"reconcile": 1} and mid["effective"] == 0
    assert waiting["evidence"] is None and waiting["uncollected"][0]["result_ref"]

    async def check_only(home, log, key):
        async with database(home) as db:
            assert (await store.one(db, "SELECT state FROM jobs WHERE id=?", (key,)))[
                "state"
            ] == "done"

    monkeypatch.setattr(session, "supervise", check_only)
    await launch(
        tmp_path, argparse.Namespace(action="cancel", key=batch.batch_id, root=repo, json=True)
    )
    final = await advance_batch(tmp_path, repo, batch.batch_id)
    (finished,) = final["items"][0]["rounds"]
    assert final["cancelled"] and final["counts"] == {"effective": 1}
    assert finished["evidence"]["result_ref"] == waiting["uncollected"][0]["result_ref"]
    assert not finished["uncollected"] and local_tools.calls.count("capture") == 1

    # Losing an original makes the prior result unverified; replay still lists the item.
    target = tmp_path / "runs" / run["run_id"] / "objects" / finished["evidence"]["result_ref"]
    target.unlink()
    damaged = await render_batch(tmp_path, project_id(repo), batch.batch_id)
    assert damaged["total"] == 1 and damaged["counts"] == {"blocked": 1}
    assert damaged["items"][0]["reason"] == "missing_artifact"
    assert local_tools.calls.count("capture") == 1
