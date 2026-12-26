"""Exercise control requests through the browser boundary and persisted workflow state."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from concuragent.api import BffConfig, create_bff_app
from concuragent.storage.artifacts import put
from concuragent.storage.db import database
from concuragent.storage.journal import Journal
from concuragent.storage.recovery import (
    approve_ticket,
    claim_lease,
    consume_approval_ticket,
    create_approval_ticket,
)
from concuragent.storage.workflow import (
    OperationKind,
    OperationReceipt,
    OperationState,
    WorkflowStore,
)
from concuragent.workflow.recovery import Cleanup, CleanupState, Inspector

CONFIG = BffConfig(port=8123)
RUN = "/api/runs/run"
APPROVAL = {"decision": "approve", "plan_ref": "plan", "action_hash": "action"}


@asynccontextmanager
async def browser(
    home: Path,
    *,
    enabled: bool = True,
    cleanup: Cleanup | None = None,
    inspector: Inspector | None = None,
) -> AsyncIterator[AsyncClient]:
    app = (
        create_bff_app(
            home, CONFIG, enable_control=True, cleanup=cleanup, inspect_side_effect=inspector
        )
        if enabled
        else create_bff_app(home, CONFIG)
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url=CONFIG.origin) as client:
        yield client


async def login(client: AsyncClient, home: Path, *, mode: str = "control") -> None:
    url = json.loads((home / "bff.json").read_bytes())["bootstrap_url"]
    assert (await client.get(url)).status_code == 303
    session = (await client.get("/api/session")).json()
    assert session["mode"] == mode
    client.headers.update({"Origin": CONFIG.origin, "X-CSRF-Token": session["csrf_token"]})


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[WorkflowStore]:
    async with database(tmp_path) as db:
        for run_id in ("run", "other"):
            await Journal(db, run_id).create(tmp_path, "{}", "{}", 0, 0)
        yield WorkflowStore(db)


@pytest.fixture
async def client(tmp_path: Path, store: WorkflowStore) -> AsyncIterator[AsyncClient]:
    async with browser(tmp_path) as client:
        await login(client, tmp_path)
        yield client


async def test_control_routes_disabled_by_default(tmp_path: Path) -> None:
    async with browser(tmp_path, enabled=False) as client:
        await login(client, tmp_path, mode="read_only")
        for path in ("approvals/ticket", "cancel", "pause", "resume", "reconcile", "reviews"):
            assert (await client.post(f"{RUN}/{path}", json={})).status_code == 404
        assert (await client.get(f"{RUN}/evidence/{'0' * 64}")).status_code == 404


async def test_control_does_not_create_a_database(tmp_path: Path) -> None:
    async with browser(tmp_path) as client:
        await login(client, tmp_path)
        response = await client.post(f"{RUN}/pause", json={"request_key": "key"})
        assert response.status_code == 404 and response.json() == {"detail": "run_not_found"}
    assert not (tmp_path / "state.sqlite3").exists()


@pytest.mark.parametrize(("decision", "status"), [("approve", "approved"), ("reject", "rejected")])
async def test_approval_decision(
    client: AsyncClient, store: WorkflowStore, decision: str, status: str
) -> None:
    await create_approval_ticket(
        store, "run", "ticket", "plan", "action", store.clock() + timedelta(hours=1)
    )
    body = {**APPROVAL, "decision": decision}
    response = await client.post(f"{RUN}/approvals/ticket", json=body)
    assert response.status_code == 200
    assert response.json()["status"] == status
    assert response.json()["decided_at"] is not None

    repeated = await client.post(f"{RUN}/approvals/ticket", json=body)
    assert repeated.status_code == 409 and repeated.json() == {"detail": "stale_approval"}
    events = await store.list_events("run")
    assert [(event.type, event.status) for event in events] == [
        ("approval_decision", status),
        ("approval_decision", "conflict"),
    ]


@pytest.mark.parametrize("decision", ["approve", "reject"])
@pytest.mark.parametrize("stale", ["plan", "action", "expired", "consumed"])
async def test_stale_approval_is_audited(
    client: AsyncClient, store: WorkflowStore, decision: str, stale: str
) -> None:
    now = store.clock()
    if stale == "expired":
        now -= timedelta(hours=2)
    await create_approval_ticket(
        store, "run", "ticket", "plan", "action", now + timedelta(hours=1), now=now
    )
    if stale == "consumed":
        await approve_ticket(store, "run", "ticket", "plan", "action")
        await consume_approval_ticket(store, "run", "ticket", "plan", "action")

    body = {**APPROVAL, "decision": decision}
    if stale == "plan":
        body["plan_ref"] = "changed_plan"
    if stale == "action":
        body["action_hash"] = "changed_action"
    response = await client.post(f"{RUN}/approvals/ticket", json=body)
    assert response.status_code == 409 and response.json() == {"detail": "stale_approval"}
    (row,) = await store.db.execute_fetchall("SELECT status FROM approval_tickets")
    assert row["status"] == ("consumed" if stale == "consumed" else "stale")
    (event,) = await store.list_events("run")
    assert event.type == "approval_decision" and event.status == "conflict"
    assert json.loads(event.refs)["error_code"] == "stale_approval"


async def test_unknown_approval_is_audited(client: AsyncClient, store: WorkflowStore) -> None:
    await create_approval_ticket(
        store, "other", "ticket", "plan", "action", store.clock() + timedelta(hours=1)
    )
    for key in ("missing", "ticket"):
        response = await client.post(f"{RUN}/approvals/{key}", json=APPROVAL)
        assert response.status_code == 409 and response.json() == {"detail": "unknown_approval"}
    events = await store.list_events("run")
    assert [json.loads(event.refs)["error_code"] for event in events] == ["unknown_approval"] * 2
    (row,) = await store.db.execute_fetchall("SELECT status FROM approval_tickets")
    assert row["status"] == "pending"


@pytest.mark.parametrize("outcome", [None, "done", "cleanup_pending", "failed"])
async def test_cancel_reuses_cleanup(
    tmp_path: Path, store: WorkflowStore, outcome: CleanupState | None
) -> None:
    calls: list[str] = []

    async def cleanup(op: OperationReceipt) -> CleanupState:
        await asyncio.sleep(0)
        calls.append(op.op_id)
        assert outcome is not None
        return outcome

    async with browser(tmp_path, cleanup=cleanup if outcome else None) as client:
        await login(client, tmp_path)
        first, replay = await asyncio.gather(
            *(client.post(f"{RUN}/cancel", json={"request_key": "cancel-1"}) for _ in range(2))
        )
        assert first.status_code == replay.status_code == 200
        result = first.json()
        assert result == replay.json() and result["run_id"] == "run"
        assert result["cleanup_state"] == ("done" if outcome == "done" else "cleanup_pending")
        (receipt,) = result["cleanup_results"]
        assert receipt["state"] == (outcome or "cleanup_pending")
        assert calls == ([receipt["op_id"]] if outcome else [])
        conflict = await client.post(f"{RUN}/cancel", json={"request_key": "cancel-2"})
        assert conflict.status_code == 409
        assert conflict.json() == {"detail": "cancel_request_key_conflict"}
    assert [event.type for event in await store.list_events("run")].count("cancel_requested") == 1


async def test_pause_resume_are_idempotent(client: AsyncClient, store: WorkflowStore) -> None:
    body = {"request_key": "shared-key"}
    for command in ("pause", "resume"):
        replies = await asyncio.gather(
            *(client.post(f"{RUN}/{command}", json=body) for _ in range(2))
        )
        assert all(r.status_code == 200 and r.json()["status"] == "recorded" for r in replies)
        assert sorted(r.json()["idempotent_replay"] for r in replies) == [False, True]
    events = await store.list_events("run")
    assert [event.type for event in events] == ["pause_requested", "resume_requested"]
    assert [json.loads(event.refs) for event in events] == [body, body]


async def test_reconcile_does_not_replay_unknown(tmp_path: Path, store: WorkflowStore) -> None:
    operations: tuple[tuple[str, OperationKind, OperationState], ...] = (
        ("unknown", "fixture_reset", "unknown"),
        ("running", "app_launch", "running"),
        ("proven", "worker_trial", "running"),
        ("done", "build", "done"),
    )
    for op_id, kind, state in operations:
        await store.record_operation("run", None, kind, "inputs", op_id=op_id)
        await store.update_operation(op_id, state)
    calls: list[str] = []

    def inspect(op: OperationReceipt) -> bool:
        calls.append(op.op_id)
        return op.op_id == "proven"

    body = {"request_key": "reconcile-1"}
    async with browser(tmp_path, inspector=inspect) as client:
        await login(client, tmp_path)
        first = await client.post(f"{RUN}/reconcile", json=body)
        assert first.status_code == 200
        assert set(first.json()["unknown_ops"]) == {"unknown", "running"}
        assert first.json()["recovered_ops"] == ["proven"]
        assert first.json()["skipped_done"] == ["done"]
    events = await store.list_events("run")
    async with browser(tmp_path, inspector=inspect) as client:
        await login(client, tmp_path)
        replay = await client.post(f"{RUN}/reconcile", json=body)
        assert replay.status_code == 200 and replay.json() == first.json()
        assert await store.list_events("run") == events
        again = await client.post(f"{RUN}/reconcile", json={"request_key": "reconcile-2"})
        assert again.status_code == 200
        assert set(again.json()["unknown_ops"]) == {"unknown", "running"}
        assert again.json()["recovered_ops"] == []
    assert sorted(calls) == ["proven", "running"]


async def test_evidence_reads_only_linked_verified_content(
    client: AsyncClient, tmp_path: Path, store: WorkflowStore
) -> None:
    folder = tmp_path / "artifacts"
    content = "caf\u00e9 evidence\n"
    ref = put(folder, content)
    await store.record_operation("run", None, "build", "inputs", op_id="build")
    await store.update_operation("build", "done", result_ref=ref)
    response = await client.get(f"{RUN}/evidence/{ref}")
    assert response.status_code == 200
    assert response.json() == {
        "run_id": "run",
        "ref": ref,
        "sha256": ref,
        "size_bytes": len(content.encode()),
        "text": content,
    }
    # A command's request key is user input and cannot link another run's artifact.
    other = "/api/runs/other"
    assert (await client.post(f"{other}/pause", json={"request_key": ref})).status_code == 200
    for endpoint in ("evidence", "artifacts"):
        assert (await client.get(f"{other}/{endpoint}/{ref}")).status_code == 404
    for malformed in ("bad-ref", "%2e%2e%2fstate.sqlite3", "%5c..%5cstate.sqlite3"):
        assert (await client.get(f"{RUN}/evidence/{malformed}")).status_code == 400
    assert (await client.get(f"{RUN}/evidence/{'0' * 64}")).status_code == 404
    (folder / ref).write_text("corrupted", encoding="utf-8")
    assert (await client.get(f"{RUN}/evidence/{ref}")).status_code == 404


@pytest.mark.parametrize(
    ("verdict", "with_source", "status"),
    [
        ("supported", True, 200),
        ("excluded", True, 200),
        ("evidence_insufficient", False, 200),
        ("supported", False, 422),
        ("excluded", False, 422),
        ("confirmed", True, 422),
    ],
)
async def test_reviews_reuse_workflow_contract(
    client: AsyncClient, store: WorkflowStore, verdict: str, with_source: bool, status: int
) -> None:
    source = {"ref": "source", "path": "Service.java", "sha256": "0" * 64}
    review = {
        "schema_version": 1,
        "review_id": "review",
        "candidate_id": "candidate",
        "review_session": "session",
        "source_refs": [{"schema_version": 1, **source}] if with_source else [],
        "verdict": verdict,
        "rationale": "checked the source",
    }
    response = await client.post(
        f"{RUN}/reviews", json={"request_key": "review-key", "review": review}
    )
    assert response.status_code == status
    if status == 422:
        assert await store.list_events("run") == []
        return
    assert response.json() == {"status": "recorded", "idempotent_replay": False}
    repeat = await client.post(
        f"{RUN}/reviews",
        json={
            "request_key": "review-key",
            "review": {**review, "rationale": "different"},
        },
    )
    assert repeat.status_code == 200 and repeat.json() == {
        "status": "recorded",
        "idempotent_replay": True,
    }
    (event,) = await store.list_events("run")
    assert event.type == "review_conclusion" and event.status == "recorded"
    assert json.loads(event.refs) == {"request_key": "review-key", "review": review}


async def test_control_security(tmp_path: Path, store: WorkflowStore) -> None:
    body = {"request_key": "key"}
    async with browser(tmp_path) as client:
        assert (await client.get(f"{RUN}/evidence/{'0' * 64}")).status_code == 401
        assert (await client.post(f"{RUN}/pause", json=body)).status_code == 401
        await login(client, tmp_path)
        for header, value, detail in (
            ("Origin", "http://evil.example", "forbidden_origin"),
            ("Host", "evil.example", "forbidden_host"),
        ):
            response = await client.post(f"{RUN}/pause", json=body, headers={header: value})
            assert response.status_code == 403 and response.json() == {"detail": detail}
        del client.headers["X-CSRF-Token"]
        response = await client.post(f"{RUN}/pause", json=body)
        assert response.status_code == 403 and response.json() == {"detail": "csrf_required"}
    assert await store.list_events("run") == []


async def test_control_respects_owner_fencing(client: AsyncClient, store: WorkflowStore) -> None:
    await claim_lease(store, "run", "worker", lease_until=datetime.now(UTC) + timedelta(hours=1))
    for command in ("cancel", "reconcile"):
        response = await client.post(f"{RUN}/{command}", json={"request_key": "key"})
        assert response.status_code == 409 and response.json() == {"detail": "stale_owner_epoch"}
    response = await client.post(f"{RUN}/approvals/ticket", json=APPROVAL)
    assert response.status_code == 409 and response.json() == {"detail": "stale_owner_epoch"}
    assert await store.list_events("run") == []
