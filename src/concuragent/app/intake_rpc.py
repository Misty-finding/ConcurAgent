"""Bounded local Core API for registered batches, separate from chat runs."""

import asyncio
import json
import re
from pathlib import Path
from typing import Any

from concuragent.app.control import approve
from concuragent.app.intake_service import Planner, advance_batch, parse_batch
from concuragent.contracts.agent import AgentSpec
from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.intake.registry import REGISTRY, registration
from concuragent.memory.facts import project_id
from concuragent.reports.intake_batch import render_batch
from concuragent.reports.session import query
from concuragent.storage import intake as store
from concuragent.storage.db import database
from concuragent.transport.rpc import Data

TARGETS = {"jvm-demo": "value:I", "scorebook": "points:I"}
ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,47}", re.ASCII)
OPTIONS = {
    "list": set(),
    "preview": {"request_id", "module", "target"},
    "submit": {"request_id", "module", "target", "group"},
    "get": {"batch_id", "item_id"},
    "advance": {"batch_id"},
    "cancel": {"batch_id"},
    "decide": {"batch_id", "item_id", "round", "run_id", "plan_ref", "action_hash", "decision"},
    "evidence": {"batch_id", "item_id", "round", "ref", "start"},
}


def ident(value: Any) -> str:
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise RunError("invalid_intake_id")
    return value


class IntakeRPC:
    def __init__(
        self,
        home: Path,
        root: Path,
        *,
        execution: bool,
        model: Planner | None,
        tokens: int = 50000,
        turns: int = 8,
    ) -> None:
        self.home, self.root = home, root.resolve(strict=True)
        for _, _, ref in REGISTRY.values():
            registration(self.root, ref)
        self.project = project_id(self.root)
        self.execution, self.model = execution, model
        self.tokens, self.turns = tokens, turns
        self.pending: dict[str, asyncio.Task[None]] = {}
        self.errors: dict[str, str] = {}
        self.gate = asyncio.Lock()

    def info(self) -> Data:
        return dict(
            sample_root=str(self.root),
            registered_modules=[dict(module=m, field=f) for m, f in TARGETS.items()],
            registered_preview=True,
            registered_execution=self.execution,
            registered_model=bool(self.model),
            tokens=self.tokens,
            turns=self.turns,
        )

    async def _advance(self, key: str, planner: Planner | None) -> None:
        try:
            await advance_batch(self.home, self.root, key, planner=planner)
        except (RunError, OSError, ValueError) as exc:
            self.errors[key] = str(exc) if isinstance(exc, RunError) else "intake_advance_failed"
        finally:
            self.pending.pop(key, None)

    def _launch(self, key: str, planner: Planner | None) -> Data:
        if key not in self.pending:
            self.errors.pop(key, None)
            self.pending[key] = asyncio.create_task(self._advance(key, planner))
        return {"batch_id": key, "active": True}

    async def _new(self, action: str, p: Data) -> Data:
        request = p.get("request_id", "")
        if not isinstance(request, str) or not re.fullmatch("[0-9a-f]{32}", request):
            raise RunError("invalid_request_id")
        preview = action == "preview"
        if not preview and not self.execution:
            raise RunError("registered_execution_disabled")
        group = "script" if preview else p.get("group", "script")
        if group not in ("script", "agent") or (group == "agent" and self.model is None):
            raise RunError("intake_model_not_configured")
        module = p.get("module")
        if not isinstance(module, str) or module not in TARGETS:
            raise RunError("unregistered_module")
        key = ("preview-" if preview else "sample-") + request
        spec = parse_batch(
            json.dumps(
                dict(
                    schema_version=1,
                    batch_id=key,
                    group=group,
                    items=[
                        dict(
                            item_id="sample",
                            module=module,
                            target=p.get("target"),
                            field=TARGETS[module],
                            tokens=self.tokens,
                            turns=self.turns,
                            seconds=900,
                            phase="first",
                        )
                    ],
                )
            ).encode()
        )
        record, _ = await asyncio.to_thread(registration, self.root, REGISTRY[module][2])
        async with database(self.home) as db:
            await store.register_batch(db, self.project, spec, {module: record})
            _, items = await store.list_items(db, self.project, key)
            slots = await store.rounds(db, items[0])
        if slots or items[0].cancelled or key in self.errors:
            return {"batch_id": key, "active": key in self.pending}
        return self._launch(key, self._planner(key, group))

    def _planner(self, key: str, group: str) -> Planner | None:
        if group == "agent":
            if not self.model:
                raise RunError("intake_model_not_configured")
            return self.model
        if group == "script":
            return Planner("intake-script", "https://offline.invalid", key.startswith("preview-"))
        return None

    async def _view(self, key: str, item_id: str | None) -> Data:
        report = await render_batch(self.home, self.project, key)
        selected = next((i for i in report["items"] if i["item_id"] == item_id), None)
        if item_id and selected is None:
            raise RunError("unknown_intake_item")
        selected = selected or report["items"][0]
        # Only one item's compact details cross RPC; source artifacts are separately paged.
        summaries = [
            {k: i[k] for k in ("item_id", "module", "state", "verdict")} for i in report["items"]
        ]
        preview = key.startswith("preview-") or any(
            r.get("approval", {}).get("intake", {}).get("plan_only")
            for r in selected["rounds"]
            if r.get("approval")
        )
        detail = {k: v for k, v in selected.items() if k != "rounds"}
        detail["rounds"] = [self._round(r) for r in selected["rounds"]]
        return dict(
            batch_id=key,
            sample_root=str(self.root),
            preview=preview,
            execution_enabled=self.execution,
            group=report["group"],
            active=key in self.pending,
            error=self.errors.get(key),
            cancelled=report["cancelled"],
            counts=report["counts"],
            total=report["total"],
            effective=report["effective"],
            items=summaries,
            item=detail,
        )

    @staticmethod
    def _round(r: Data) -> Data:
        compact = {
            k: r.get(k)
            for k in (
                "round",
                "run_id",
                "status",
                "reason",
                "plan_ref",
                "prior_ref",
                "vote",
                "usage",
                "mode",
                "real_requests",
                "waiting_for_reconcile",
                "dependency_error",
            )
        }
        job = r.get("evidence")
        if job:
            compact["evidence"] = {
                k: job.get(k)
                for k in (
                    "result_ref",
                    "entry_id",
                    "coverage",
                    "verdict",
                    "reason",
                    "cleanup",
                    "witness",
                )
            }
        approval = r.get("approval")
        if approval and not r.get("dependency_error"):
            compact["approval"] = {k: approval[k] for k in ("action_hash", "expires", "intake")}
        compact["stage"] = (r.get("jobs") or [{}])[-1].get("stage")
        return compact

    async def dispatch(self, action: str, p: Data) -> Data:
        if action not in OPTIONS or p.keys() - OPTIONS[action]:
            raise RunError("invalid_intake_request")
        if action == "list":
            async with database(self.home) as db:
                rows = await db.execute_fetchall(
                    "SELECT batch_id,cancelled FROM intake_batches WHERE project=? ORDER BY rowid DESC LIMIT 50",
                    (self.project,),
                )
            return self.info() | {"batches": [dict(r) for r in rows]}
        if action in ("preview", "submit"):
            async with self.gate:
                return await self._new(action, p)
        key = ident(p.get("batch_id"))
        if action == "get":
            return await self._view(key, ident(p["item_id"]) if p.get("item_id") else None)
        if action == "evidence":
            return await self._evidence(key, p)
        async with self.gate:
            async with database(self.home) as db:
                manifest, items = await store.list_items(db, self.project, key)
                if action == "cancel":
                    await store.cancel_batch(db, self.project, key)
                    return {"batch_id": key, "cancelled": True}
                slots = [slot for item in items for slot in await store.rounds(db, item)]
            if not self.execution and not key.startswith("preview-"):
                raise RunError("registered_execution_disabled")
            if action == "decide":
                return await self._decide(key, p)
            planner = self._planner(key, manifest.group)
            for slot in slots:
                spec = AgentSpec.model_validate_json(slot.request)
                if spec.intake_plan_only != key.startswith("preview-"):
                    raise RunError("preview_cannot_execute")
                if spec.intake_manual is None and (
                    not self.model
                    or (spec.model, spec.endpoint) != (self.model.model, self.model.endpoint)
                ):
                    raise RunError("intake_model_profile_mismatch")
            if not slots and not key.startswith(("preview-", "sample-")):
                planner = None
            return self._launch(key, planner)

    @staticmethod
    def _chosen(view: Data, p: Data) -> Data:
        number = p.get("round")
        if type(number) is not int or number not in (1, 2):
            raise RunError("invalid_intake_round")
        for slot in view["item"]["rounds"]:
            if slot["round"] == number and slot["run_id"]:
                return dict(slot)
        raise RunError("unknown_intake_round")

    async def _decide(self, key: str, p: Data) -> Data:
        view = await self._view(key, ident(p.get("item_id")))
        slot = self._chosen(view, p)
        ticket = slot.get("approval", {})
        answer = p.get("decision")
        if answer not in ("allow", "deny"):
            raise RunError("invalid_decision")
        if answer == "allow" and (view["preview"] or not self.execution):
            raise RunError("preview_cannot_execute")
        if (
            view["cancelled"]
            or not ticket
            or slot["status"] != "waiting"
            or slot["round"] != view["item"]["rounds"][-1]["round"]
            or (slot["run_id"], slot["plan_ref"], ticket.get("action_hash"))
            != (p.get("run_id"), p.get("plan_ref"), p.get("action_hash"))
        ):
            raise RunError("approval_stale")
        if (slot["vote"] or {}).get("decision") != answer:
            await approve(self.home, slot["run_id"], ticket["action_hash"], answer)
        return {"batch_id": key, "recorded": True}

    async def _evidence(self, key: str, p: Data) -> Data:
        view = await self._view(key, ident(p.get("item_id")))
        slot = self._chosen(view, p)
        ref = p.get("ref")
        start = p.get("start", 1)
        job = slot.get("evidence") or {}
        if (
            not isinstance(ref, str)
            or ref != job.get("result_ref")
            or type(start) is not int
            or start < 1
        ):
            raise RunError("unknown_receipt")
        evidence = await query(self.home, slot["run_id"], "evidence", ref=ref, start=1, lines=1)
        raw = json.dumps(json.loads(evidence["text"]), ensure_ascii=False, indent=2).splitlines()
        if start > len(raw):
            raise RunError("invalid_range")
        return {
            **evidence,
            "start": start,
            "total_lines": len(raw),
            "text": "\n".join(raw[start - 1 : start + 19])[:20000],
        }
