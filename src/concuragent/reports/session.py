"""本地查询仅访问已持久化的事件与工件，不唤醒执行。"""

import asyncio
import json
from pathlib import Path
from typing import Any

from concuragent.budget.ledger import usage
from concuragent.budget.remote import account
from concuragent.context.compact import redact
from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.frame import Frame
from concuragent.contracts.plan import Receipt
from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.diagnosis import Decision
from concuragent.observability.metrics import summarize
from concuragent.policy.approvals import task_identity
from concuragent.reports import diagnosis
from concuragent.runtime.session import run_folder
from concuragent.storage.artifacts import digest, get
from concuragent.storage.db import database
from concuragent.storage.journal import Journal
from concuragent.tools.invoke import page


async def query(
    home: Path, key: str, command: str = "status", *, ref: str = "", start: int = 1, lines: int = 20
) -> dict[str, Any]:
    """按同一 Run 的已提交回执定位工件，不接受任意路径。"""
    folder = run_folder(home, key)
    async with database(home) as db:
        log = Journal(db, key)
        await db.execute("BEGIN")
        row = await log.load()
        frame = Frame.model_validate_json(row["frame"])
        data: dict[str, Any] = {
            "run_id": key,
            "mode": "scripted",
            "status": row["status"],
            "next": frame.resume_at or row["cursor"],
            "error": frame.error,
            "workspace": str(folder / "work"),
            "budget": await usage(db, key),
            "real_requests": 0,
            "revision": frame.snapshot,
        }
        async with db.execute("SELECT * FROM agent_runs WHERE run_id=?", (key,)) as cur:
            agent = await cur.fetchone()
        if agent:
            pool = await account(db, key)
            plan = json.loads(row["plan"])
            demo = plan["endpoint"] == "https://offline.invalid"
            data.update(
                mode="demo" if demo else "responses",
                goal=plan["goal"],
                session=agent["session_id"],
                budget=pool,
                real_requests=0 if demo else pool["dispatched"],
                answer=frame.answer,
                review=frame.review,
                verification=frame.verification,
            )
            calls = await db.execute_fetchall(
                """SELECT request_id,turn,role,reserved,state,
                actual,elapsed_ms FROM model_calls WHERE run_id=? ORDER BY turn""",
                (key,),
            )
            data["calls"] = [dict(r) for r in calls]
            if command == "report" and frame.diagnosis_ref and plan["goal"] != "diagnose":
                raise RunError("task_changed")
            if command == "report" and plan["goal"] == "diagnose":
                (session,) = await db.execute_fetchall(
                    "SELECT project FROM sessions WHERE id=?", (agent["session_id"],)
                )
                if agent["goal_hash"] != task_identity(
                    session["project"],
                    row["plan"],
                    pool["token_limit"],
                    pool["turn_limit"],
                    False,
                    False,
                ):
                    raise RunError("task_changed")
                decision, evidence = await diagnosis.recompute(
                    log,
                    folder,
                    AgentSpec.model_validate_json(row["plan"]),
                    frame,
                    row["status"] == "completed",
                )
                data.update(decision.model_dump(mode="json"))
                data.update(evidence)
                data.update(
                    answer=decision.summary,
                    review="",
                    diagnosis_ref=frame.diagnosis_ref,
                    recomputed=decision.findings[0].verdict,
                    task={
                        "goal": "diagnose",
                        "business": plan.get("business"),
                        "counter": plan.get("counter"),
                        **({"intake": plan["intake"]} if plan.get("intake") else {}),
                    },
                )
            elif command == "report" and plan["goal"] == "inspect":
                data["inspection"] = True
            elif command == "report" and plan.get("business") and plan["goal"] == "repair":
                # 和回执读自同一事务，取消时可能只有 worker 完成记录。
                data["task"] = {
                    "prompt": redact(plan["prompt"]),
                    "model": plan["model"],
                    "goal": plan["goal"],
                    "business": plan["business"],
                    "input_snapshot": frame.input_snapshot,
                    "origin": frame.origin,
                    "created_at": row["created_at"],
                }
                records = await db.execute_fetchall(
                    """SELECT j.id,j.call_id,j.state,j.snapshot,j.result_ref,j.plan_hash,
                    x.kind,x.profile,c.action_hash
                    FROM jobs j JOIN experiments x ON x.job_id=j.id
                    LEFT JOIN calls c ON c.run_id=j.run_id AND CAST(c.turn AS TEXT)=j.call_id
                    WHERE j.run_id=? ORDER BY j.rowid""",
                    (key,),
                )
                data["records"] = {r["id"]: dict(r) for r in records}
            if frame.study_ref and plan.get("matrix"):
                manifest = json.loads(get(folder / "objects", frame.study_ref))
                if manifest["run_id"] != key or manifest["snapshot"] != frame.origin:
                    raise RunError("study_drift")
                data["study"] = manifest
            if frame.job_id:
                jobs = await db.execute_fetchall(
                    """SELECT j.id,j.state,j.result_ref,j.snapshot,
                    (SELECT node FROM experiment_events e WHERE e.job_id=j.id ORDER BY seq DESC LIMIT 1)
                    AS stage FROM jobs j WHERE j.run_id=? ORDER BY j.rowid""",
                    (key,),
                )
                data["jobs"] = [dict(r) for r in jobs]
                data["waiting"] = frame.waiting
                if command == "trace":
                    experiment_events = await db.execute_fetchall(
                        """SELECT e.seq,e.node,e.job_id,e.epoch,e.ts
                        FROM experiment_events e JOIN jobs j ON j.id=e.job_id WHERE j.run_id=? ORDER BY e.seq""",
                        (key,),
                    )
                    data["experiment_events"] = [dict(e) for e in experiment_events]
            if frame.waiting == "approval":
                async with db.execute(
                    "SELECT action_hash,expires FROM approvals WHERE run_id=? AND turn=?",
                    (key, frame.turn),
                ) as cur:
                    approval = await cur.fetchone()
                if approval:
                    data["approval"] = {**dict(approval), "action": json.loads(frame.response)}
                    if plan.get("intake"):
                        from concuragent.domains.concurrency.intake.agent import approval_view

                        data["approval"]["intake"] = await asyncio.to_thread(
                            approval_view, folder, frame.experiment_plan
                        )
                        data["approval"]["intake"]["plan_only"] = plan.get(
                            "intake_plan_only", False
                        )
                    if plan.get("collect_jvm"):
                        data["approval"]["capture"] = json.loads(frame.experiment_plan)["capture"]
                    if plan.get("matrix"):
                        raw = json.loads(frame.experiment_plan)
                        data["approval"]["matrix"] = {
                            k: raw[k]
                            for k in (
                                "target",
                                "slots",
                                "seeds",
                                "driver_seed",
                                "repeats",
                                "variants",
                            )
                        }
                        data["approval"]["matrix"].update(
                            plan_hash=digest(frame.experiment_plan.encode()),
                            requests=(17 if raw.get("setup") else 16) * raw["slots"],
                            setup=raw.get("setup"),
                            case=plan["business"],
                        )
        if command == "trace":
            events = await log.events()
            rows = await db.execute_fetchall(
                """
                SELECT t.*, t.run_id||':'||t.seq event_id, coalesce(a.node,w.node) node,
                       a.turn,a.elapsed_ms,w.job_id,w.epoch,coalesce(a.snapshot,j.snapshot) snapshot,
                       m.request_id,m.reserved,m.actual,json_extract(m.reply,'$.call_id') call_id
                FROM timeline t LEFT JOIN events a ON t.actor='agent' AND a.run_id=t.run_id AND a.seq=t.source_seq
                LEFT JOIN experiment_events w ON t.actor='worker' AND w.seq=t.source_seq
                LEFT JOIN jobs j ON j.id=w.job_id
                LEFT JOIN model_calls m ON m.run_id=a.run_id AND m.turn=a.turn
                WHERE t.run_id=? ORDER BY t.seq""",
                (key,),
            )
            data["timeline"] = [dict(r) for r in rows]
            return {**data, "events": events, "metrics": summarize(events, data.get("calls", []))}
        rows = await db.execute_fetchall(
            "SELECT receipt FROM calls WHERE run_id=? ORDER BY turn", (key,)
        )
        items = [Receipt.model_validate_json(entry["receipt"]) for entry in rows]
        if command == "evidence":
            item = next((r for r in items if ref in (str(r.turn), r.ref, r.result_ref)), None)
            if item:
                obj = ref if item.result_ref == ref else item.ref
            elif ref and ref in data.get("study", {}).get("refs", {}).values():
                obj = ref
            elif ref and ref == frame.diagnosis_ref:
                obj = ref
            elif ref and await db.execute_fetchall(
                "SELECT 1 FROM jobs WHERE run_id=? AND state='done' AND result_ref=?", (key, ref)
            ):
                obj = ref
            elif ref and frame.diagnosis_ref:
                # 只开放本次已发布裁决实际引用的矩阵原件，不能按任意对象摘要取文件。
                decision = Decision.model_validate_json(
                    get(folder / "objects", frame.diagnosis_ref)
                )
                index = decision.evidence_index
                if (
                    index.run_id != key
                    or index.snapshot != frame.origin
                    or index.job_id != frame.job_id
                    or index.producer
                    not in ("concuragent/p5.2", "concuragent/p5.5", "concuragent/intake-v1")
                    or ref not in index.input_refs
                ):
                    raise RunError("unknown_receipt")
                obj = ref
            else:
                raise RunError("unknown_receipt")
            raw = await asyncio.to_thread(get, folder / "objects", obj)
            return {
                "run_id": key,
                "ref": obj,
                "turn": item.turn if item else None,
                "start": start,
                "total_lines": len(raw.splitlines() or [""]),
                "text": page(raw, start, lines),
            }
        return {**data, "receipts": [item.model_dump(mode="json") for item in items]}


async def recent(home: Path) -> dict[str, Any]:
    async with database(home) as db:
        rows = await db.execute_fetchall(
            "SELECT id,status,cursor,created_at FROM runs ORDER BY rowid DESC LIMIT 20"
        )
        return {"runs": [dict(row) for row in rows]}


def render_session(data: dict[str, Any], as_json: bool) -> str:
    if as_json or "runs" in data or "events" in data:
        return json.dumps(data, ensure_ascii=False, indent=None if as_json else 2)
    if "text" in data:
        return str(data["text"])
    pool = data["budget"]
    rows = [
        f"Run: {data['run_id']}   {data['status']} → {data['next']}",
        f"工作副本: {data['workspace']}",
        f"模拟额度: {pool['used']}/{pool['token_limit']}，预留 {pool['held']}，轮数 {pool['turns']}",
    ]
    for r in data["receipts"]:
        detail = r["path"] or ""
        if r["tool"] == "test":
            detail = f"exit={r['exit_code']}，运行 {r['tests_run']} 项"
        rows.append(f"  #{r['turn']} {r['tool']} {detail}   {r['ref'][:12]}")
    if data["error"]:
        rows.append(f"停止原因: {data['error']}")
    if data["mode"] in {"responses", "demo"}:
        rows[2] = (
            f"Token: {pool['used']} / {pool['token_limit']}，未知保留 {pool['unknown']}，在途 {pool['held']}"
        )
        rows.extend([data["answer"], data["review"], f"验证：{data['verification']}"])
        if "approval" in data:
            rows.append(json.dumps(data["approval"], ensure_ascii=False))
    return "\n".join(rows)
