"""Rebind the approval and current lease before dispatching a saved intake job."""

import sqlite3
import time
from collections.abc import Callable
from pathlib import Path

from concuragent.contracts.agent import AgentSpec, Reply
from concuragent.contracts.frame import Frame
from concuragent.contracts.plan import Experiment
from concuragent.contracts.run import RunError
from concuragent.model.plan import tool_call
from concuragent.policy.approvals import identity
from concuragent.storage.artifacts import digest

from .agent import verify_profile
from .evidence import Pair
from .runner import run_pair


def execute(
    db: sqlite3.Connection,
    folder: Path,
    job: Path,
    row: sqlite3.Row,
    check: Callable[[], None],
) -> Pair:
    check()
    task = db.execute(
        """SELECT r.plan,r.frame,a.action_hash,a.decision,a.expires,m.reply,m.state
        FROM runs r JOIN approvals a ON a.run_id=r.id
        JOIN model_calls m ON m.run_id=r.id AND m.turn=a.turn AND m.role='agent'
        WHERE r.id=? AND a.turn=?""",
        (row["run_id"], row["call_id"]),
    ).fetchone()
    if task is None:
        raise RunError("approval_stale")
    saved_spec, saved_frame, ticket, decision, expires, reply, state = task
    spec = AgentSpec.model_validate_json(saved_spec)
    f = Frame.model_validate_json(saved_frame)
    if (
        not spec.intake
        or spec.intake_plan_only
        or f.job_id != job.name
        or f.waiting != "job"
        or f.snapshot != f.origin
        or f.snapshot != row["snapshot"]
        or str(f.turn) != row["call_id"]
        or f.experiment_plan != row["profile"]
        or decision != "allow"
        or state != "settled"
        or not reply
        or ticket != f.approved_hash
        or ticket != identity(spec, folder.name, f.turn, f.snapshot, f.response, f.experiment_plan)
        or f.action_hash != digest((f.snapshot + f.response).encode())
    ):
        raise RunError("approval_stale")
    native = Reply.model_validate_json(reply)
    action = Experiment.model_validate_json(f.response)
    if tool_call(native) != action or f.call_id != (native.call_id or f"call_{f.turn}"):
        raise RunError("action_changed")
    profile = verify_profile(folder, spec, f)
    if profile.plan_ref != row["plan_hash"]:
        raise RunError("plan_drift")
    return run_pair(
        folder, job, profile.plan_ref, profile.scope, check, replay_only=expires <= time.time()
    )
