"""Transactional claims and trusted run indexes for registered intake batches."""

import json
import time
from dataclasses import dataclass

import aiosqlite

from concuragent.budget.remote import balance_after
from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.frame import Frame
from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.intake.batch import BatchSpec, ItemSpec
from concuragent.domains.concurrency.intake.contracts import ModuleSpec
from concuragent.domains.concurrency.intake.decision import Observation
from concuragent.domains.concurrency.intake.plan import canonical

from .artifacts import digest
from .db import transaction

PREFIX = "intake/"
MIN_FOLLOWUP_TOKENS = 4096
MIN_FOLLOWUP_TURNS = 2


@dataclass(frozen=True, slots=True)
class Item:
    key: str
    batch: str
    project: str
    spec: ItemSpec
    module_ref: str
    snapshot: str
    deadline: float
    cancelled: bool
    error: str | None = None
    entries: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Round:
    item_key: str
    number: int
    client_key: str
    request: str
    tokens: int
    turns: int
    prior_ref: str | None
    plan_ref: str | None
    run_id: str | None


async def one(db: aiosqlite.Connection, sql: str, args: tuple[object, ...]) -> aiosqlite.Row | None:
    async with db.execute(sql, args) as cur:
        return await cur.fetchone()


def _round(row: aiosqlite.Row) -> Round:
    return Round(
        *(
            row[k]
            for k in (
                "item_key",
                "round_no",
                "client_key",
                "request",
                "tokens",
                "turns",
                "prior_ref",
                "plan_ref",
                "run_id",
            )
        )
    )


async def register_batch(
    db: aiosqlite.Connection,
    project: str,
    batch: BatchSpec,
    modules: dict[str, ModuleSpec],
) -> None:
    async with transaction(db):
        old = await one(db, "SELECT * FROM intake_batches WHERE batch_id=?", (batch.batch_id,))
        raw = canonical(batch)
        if old:
            if old["project"] != project or old["manifest"] != raw:
                raise RunError("intake_batch_conflict")
            return
        await db.execute(
            "INSERT INTO intake_batches(batch_id,project,manifest) VALUES(?,?,?)",
            (batch.batch_id, project, raw),
        )
        now = time.time()
        for index, spec in enumerate(batch.items):
            module = modules[spec.module]
            key = digest(f"{project}/{batch.batch_id}/{spec.item_id}".encode())
            await db.execute(
                "INSERT INTO intake_items VALUES(?,?,?,?,?,?,?,NULL)",
                (
                    key,
                    batch.batch_id,
                    index,
                    digest(canonical(module).encode()),
                    module.snapshot,
                    json.dumps([e.entry_id for e in module.entries]),
                    now + spec.seconds,
                ),
            )


async def list_items(
    db: aiosqlite.Connection,
    project: str,
    batch_id: str,
) -> tuple[BatchSpec, list[Item]]:
    row = await one(
        db,
        "SELECT * FROM intake_batches WHERE batch_id=? AND project=?",
        (batch_id, project),
    )
    if row is None:
        raise RunError("unknown_intake_batch")
    batch = BatchSpec.model_validate_json(row["manifest"])
    stored = list(
        await db.execute_fetchall(
            "SELECT * FROM intake_items WHERE batch_id=? ORDER BY ordinal",
            (batch_id,),
        )
    )
    if [s["ordinal"] for s in stored] != list(range(len(batch.items))):
        raise RunError("intake_batch_mismatch")
    return batch, [
        Item(
            s["item_key"],
            batch_id,
            project,
            spec,
            s["module_ref"],
            s["snapshot"],
            s["deadline"],
            bool(row["cancelled"]),
            s["last_error"],
            tuple(json.loads(s["entries"])),
        )
        for s, spec in zip(stored, batch.items, strict=True)
    ]


async def rounds(db: aiosqlite.Connection, item: Item) -> list[Round]:
    return [
        _round(row)
        for row in await db.execute_fetchall(
            """SELECT d.item_key,d.round_no,d.client_key,d.request,d.tokens,d.turns,d.prior_ref,d.plan_ref,
            coalesce(d.run_id,a.run_id) AS run_id
            FROM intake_rounds d LEFT JOIN agent_runs a USING(client_key)
            WHERE d.item_key=? ORDER BY d.round_no""",
            (item.key,),
        )
    ]


async def reserve_round(
    db: aiosqlite.Connection,
    item: Item,
    number: int,
    spec: AgentSpec,
    previous: Observation | None = None,
) -> Round:
    """Bind one planner recipe to a slot; calculate remaining resources in the write transaction."""
    if number not in (1, 2) or (number == 2) != (previous is not None):
        raise RunError("invalid_intake_round")
    request = spec.model_dump_json()
    ref = previous.result_ref if previous else None
    if (
        spec.intake != item.module_ref
        or spec.intake_target != item.spec.field
        or (spec.intake_skip, spec.intake_previous)
        != ((previous.receipts[1].entry_id, ref) if previous else (None, None))
    ):
        raise RunError("intake_round_mismatch")
    async with transaction(db):
        current = await one(
            db,
            """SELECT b.project,b.cancelled,i.deadline,i.snapshot,i.module_ref
            FROM intake_items i JOIN intake_batches b USING(batch_id) WHERE i.item_key=?""",
            (item.key,),
        )
        if not current or (current["project"], current["snapshot"], current["module_ref"]) != (
            item.project,
            item.snapshot,
            item.module_ref,
        ):
            raise RunError("intake_round_mismatch")
        existing = await one(
            db, "SELECT * FROM intake_rounds WHERE item_key=? AND round_no=?", (item.key, number)
        )
        if existing:
            result = _round(existing)
            if (result.request, result.prior_ref) != (request, ref):
                raise RunError("intake_round_conflict")
            return result
        if current["cancelled"]:
            raise RunError("cancelled")
        if current["deadline"] <= time.time():
            raise RunError("deadline")
        tokens, turns = item.spec.tokens, item.spec.turns
        if previous:
            source = await one(
                db,
                """SELECT d.run_id,d.plan_ref,r.status,r.frame,j.result_ref,w.consumed
                FROM intake_rounds d JOIN runs r ON r.id=d.run_id
                JOIN jobs j ON j.run_id=r.id AND j.state='done'
                JOIN wakeups w ON w.job_id=j.id
                WHERE d.item_key=? AND d.round_no=1 AND j.plan_hash=d.plan_ref""",
                (item.key,),
            )
            if (
                not source
                or (
                    source["run_id"],
                    source["plan_ref"],
                    source["status"],
                    source["result_ref"],
                    source["consumed"],
                )
                != (previous.run_id, previous.plan_ref, "completed", ref, 1)
                or (
                    Frame.model_validate_json(source["frame"]).origin != item.snapshot
                    or previous.snapshot != item.snapshot
                    or not previous.cleanup_complete
                    or previous.analysis_reason != "target_not_covered"
                    or previous.receipts[1].coverage != "not_covered"
                )
            ):
                raise RunError("intake_previous_unverified")
            tokens, turns, pending = await balance_after(db, previous.run_id)
            if pending:
                raise RunError("usage_unknown")
            if tokens < MIN_FOLLOWUP_TOKENS or turns < MIN_FOLLOWUP_TURNS:
                raise RunError("budget_or_deadline_exhausted")
        client_key = f"{PREFIX}{item.key}/{number}"
        await db.execute(
            """INSERT INTO intake_rounds(item_key,round_no,client_key,request,tokens,turns,prior_ref)
               VALUES(?,?,?,?,?,?,?)""",
            (item.key, number, client_key, request, tokens, turns, ref),
        )
        return Round(item.key, number, client_key, request, tokens, turns, ref, None, None)


async def grant(
    db: aiosqlite.Connection,
    key: str,
    project: str,
    request: str,
    tokens: int,
    turns: int,
) -> float:
    row = await one(
        db,
        """SELECT b.project,b.cancelled,r.request,r.tokens,r.turns,i.deadline
        FROM intake_rounds r JOIN intake_items i USING(item_key)
        JOIN intake_batches b USING(batch_id) WHERE r.client_key=?""",
        (key,),
    )
    if not row or (row["project"], row["request"], row["tokens"], row["turns"]) != (
        project,
        request,
        tokens,
        turns,
    ):
        raise RunError("intake_grant_mismatch")
    if row["cancelled"]:
        raise RunError("cancelled")
    deadline = float(row["deadline"])
    if deadline <= time.time():
        raise RunError("deadline")
    return deadline


async def bind_run(db: aiosqlite.Connection, item: Item, round_: Round, run_id: str) -> None:
    async with transaction(db):
        row = await one(
            db,
            """SELECT r.plan,r.frame,s.project FROM runs r
            JOIN agent_runs a ON a.run_id=r.id JOIN sessions s ON s.id=a.session_id
            WHERE r.id=? AND a.client_key=?""",
            (run_id, round_.client_key),
        )
        if (
            not row
            or row["project"] != item.project
            or row["plan"] != round_.request
            or Frame.model_validate_json(row["frame"]).origin != item.snapshot
        ):
            raise RunError("intake_round_mismatch")
        cursor = await db.execute(
            "UPDATE intake_rounds SET run_id=? WHERE client_key=? AND (run_id IS NULL OR run_id=?)",
            (run_id, round_.client_key, run_id),
        )
        if cursor.rowcount != 1:
            raise RunError("intake_round_conflict")


async def bind_plan(db: aiosqlite.Connection, run_id: str, plan_ref: str) -> None:
    async with transaction(db):
        row = await one(db, "SELECT plan_ref FROM intake_rounds WHERE run_id=?", (run_id,))
        if row is None:
            return
        if row["plan_ref"] not in (None, plan_ref):
            raise RunError("intake_round_conflict")
        await db.execute("UPDATE intake_rounds SET plan_ref=? WHERE run_id=?", (plan_ref, run_id))


async def set_error(db: aiosqlite.Connection, item: Item, error: str | None) -> None:
    await db.execute("UPDATE intake_items SET last_error=? WHERE item_key=?", (error, item.key))


async def active_item(db: aiosqlite.Connection, batch_id: str) -> str | None:
    row = await one(
        db,
        """SELECT d.item_key FROM jobs j JOIN intake_rounds d ON d.run_id=j.run_id
        JOIN intake_items i USING(item_key) WHERE i.batch_id=? AND j.state IN ('queued','active')""",
        (batch_id,),
    )
    return str(row["item_key"]) if row else None


async def cancel_batch(db: aiosqlite.Connection, project: str, batch_id: str) -> None:
    async with transaction(db):
        cursor = await db.execute(
            "UPDATE intake_batches SET cancelled=1 WHERE batch_id=? AND project=?",
            (batch_id, project),
        )
        if not cursor.rowcount:
            raise RunError("unknown_intake_batch")
        select = """SELECT a.run_id FROM agent_runs a JOIN intake_rounds d USING(client_key)
            JOIN intake_items i USING(item_key) WHERE i.batch_id=?"""
        await db.execute(f"UPDATE agent_runs SET cancel=1 WHERE run_id IN ({select})", (batch_id,))
        await db.execute(
            f"""UPDATE approvals SET decision='deny'
            WHERE decision='pending' AND run_id IN ({select})""",
            (batch_id,),
        )
        await db.execute(
            f"UPDATE jobs SET state='cancelled' WHERE state='queued' AND run_id IN ({select})",
            (batch_id,),
        )
