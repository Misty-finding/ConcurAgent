"""Queries for committed workflow views. Use a single read transaction per response."""

from dataclasses import dataclass
from typing import Literal

import aiosqlite

from concuragent.storage.workflow import TaskAttempt, WorkflowStore

type RunKind = Literal["legacy", "workflow", "single-entry-m1a"]
type RunStatus = Literal[
    "running", "waiting", "paused", "completed", "failed", "partial", "cancelled"
]

_RUNS = """WITH catalog AS (
    SELECT r.rowid AS position, r.id AS run_id, r.root, r.status, r.revision,
    r.cursor, r.created_at, COALESCE(m.schema_version,1) AS schema_version,
    CASE
        WHEN json_extract(
            CASE WHEN json_valid(r.plan) THEN r.plan END, '$.workflow'
        )='single-entry-m1a' THEN 'single-entry-m1a'
        WHEN m.schema_version IS NOT NULL THEN 'workflow'
        ELSE 'legacy'
    END AS kind
    FROM runs r LEFT JOIN workflow_schema_meta m ON m.run_id=r.id
)
SELECT c.*, CASE WHEN kind <> 'legacy' THEN COALESCE(
    (SELECT e.status FROM workflow_events e WHERE e.run_id=c.run_id
        AND e.type IN ('workflow_finished','attempt_finished','report_failed')
        ORDER BY e.seq DESC LIMIT 1),
    CASE
        WHEN EXISTS (SELECT 1 FROM task_attempts a
                     WHERE a.run_id=c.run_id AND a.status='unknown') THEN 'unknown'
        WHEN EXISTS (SELECT 1 FROM operation_receipts o
                     WHERE o.run_id=c.run_id AND o.state='cleanup_pending') THEN 'cleanup_pending'
        WHEN EXISTS (SELECT 1 FROM operation_receipts o
                     WHERE o.run_id=c.run_id AND o.state='unknown') THEN 'unknown'
        WHEN kind='single-entry-m1a' AND c.status='running' AND EXISTS (
            SELECT 1 FROM task_attempts a WHERE a.run_id=c.run_id AND a.status='running'
        ) THEN 'running'
    END
) END AS workflow_status FROM catalog c"""


async def read_run(store: WorkflowStore, run_id: str, root: str | None) -> aiosqlite.Row | None:
    clause = " WHERE c.run_id=?" if root is None else " WHERE c.run_id=? AND c.root=?"
    return await store._one(_RUNS + clause, (run_id,) if root is None else (run_id, root))


async def list_runs(
    store: WorkflowStore,
    root: str,
    *,
    before: int | None,
    limit: int,
    status: RunStatus | None,
    kind: RunKind | None,
) -> list[aiosqlite.Row]:
    # Rowids already provide a strict, stable ordering when timestamps tie.
    rows = await store.db.execute_fetchall(
        _RUNS + """ WHERE c.root=? AND (? IS NULL OR c.position<?)
        AND (? IS NULL OR c.status=?) AND (? IS NULL OR c.kind=?)
        ORDER BY c.position DESC LIMIT ?""",
        (root, before, before, status, status, kind, kind, limit),
    )
    return list(rows)


@dataclass(frozen=True, slots=True)
class StageAdmission:
    seq: int
    stage: str
    task_id: str
    ts: str
    status: str
    mode: str | None


async def list_stage_admissions(store: WorkflowStore, run_id: str) -> list[StageAdmission]:
    rows = await store.db.execute_fetchall(
        """SELECT seq,stage,task_id,ts,status,
        CASE json_type(refs,'$.mode') WHEN 'text' THEN json_extract(refs,'$.mode') END AS mode
        FROM workflow_events WHERE run_id=? AND type='stage_admittance' ORDER BY seq""",
        (run_id,),
    )
    return [StageAdmission(**dict(row)) for row in rows]


async def list_attempts(store: WorkflowStore, run_id: str) -> list[TaskAttempt]:
    rows = await store.db.execute_fetchall(
        "SELECT * FROM task_attempts WHERE run_id=? ORDER BY task_id,attempt_no", (run_id,)
    )
    return [TaskAttempt(**dict(row)) for row in rows]
