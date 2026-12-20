"""Recompute a matched manual / script / agent comparison from saved intake reports."""

import argparse
import asyncio
import json
from collections import Counter
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from concuragent.contracts.intake import Identifier, Version
from concuragent.contracts.run import RunError
from concuragent.domains.concurrency.contracts import Contract
from concuragent.domains.concurrency.intake.batch import Group
from concuragent.domains.concurrency.study.catalog import Json
from concuragent.memory.facts import project_id
from concuragent.reports.intake_batch import render_batch

Second = Annotated[int, Field(ge=0, le=86400)]
EvidenceMode = Literal["synthetic", "measured"]


class Timing(Contract):
    item_id: Identifier
    round: Literal[0, 1, 2]
    preparation: Second | None
    approval: Second | None
    correction: Second | None
    review: Second | None

    @property
    def seconds(self) -> int | None:
        raw = (self.preparation, self.approval, self.correction, self.review)
        return sum(x for x in raw if x is not None) if None not in raw else None


class Arm(Contract):
    group: Group
    batch_id: Identifier
    timing: tuple[Timing, ...]

    @model_validator(mode="after")
    def unique_times(self) -> Self:
        if len({(t.item_id, t.round) for t in self.timing}) != len(self.timing):
            raise ValueError("duplicate_timing")
        return self


class Design(Contract):
    schema_version: Version
    evidence: EvidenceMode
    truth: dict[str, Literal["positive", "protected", "unknown"]]
    arms: tuple[Arm, ...]

    @model_validator(mode="after")
    def matched_arms(self) -> Self:
        if len(self.arms) != 3 or {a.group for a in self.arms} != {"manual", "script", "agent"}:
            raise ValueError("comparison_requires_three_groups")
        if len({a.batch_id for a in self.arms}) != 3:
            raise ValueError("duplicate_batch")
        return self


def _effective_verdict(row: Json) -> str | None:
    if any(view.get("dependency_error") for view in row["rounds"]):
        return None
    for view in reversed(row["rounds"]):
        job = view.get("evidence") or {}
        if (
            job.get("cleanup") is True
            and job.get("verdict") in ("confirmed", "not_reproduced")
            and [t["disposition"] for t in job.get("trials", [])] == ["control_ok", "review"]
            and not view.get("waiting_for_reconcile", False)
        ):
            return str(job["verdict"])
    return None


def _counts(rows: list[Json]) -> Json:
    valid = sum(r["effective"] for r in rows)
    time_known = all(r["human_seconds"] is not None for r in rows)
    seconds = sum(r["human_seconds"] for r in rows) if time_known else None
    return dict(
        planned=len(rows),
        effective=valid,
        human_seconds=seconds,
        effective_per_human_hour=round(valid * 3600 / seconds, 4) if seconds else None,
        states=dict(Counter(r["state"] for r in rows)),
        positive_misses=sum(
            r["truth"] == "positive" and r["effective"] and r["verdict"] == "not_reproduced"
            for r in rows
        ),
        protected_false_confirmations=sum(
            r["truth"] == "protected" and r["effective"] and r["verdict"] == "confirmed"
            for r in rows
        ),
        known_unresolved=sum(r["truth"] != "unknown" and not r["effective"] for r in rows),
        handoffs=sum(r["handoff"] for r in rows),
    )


def score_arm(batch: Json, arm: Arm, truth: dict[str, str], evidence: EvidenceMode) -> Json:
    if (batch["batch_id"], batch["group"]) != (arm.batch_id, arm.group):
        raise RunError("intake_eval_batch_mismatch")
    timing = {(t.item_id, t.round): t for t in arm.timing}
    observations: list[Json] = []
    items: list[Json] = []
    for item in batch["items"]:
        identifier = item["item_id"]
        rows = []
        # Round zero can capture pre-run intake work; for a never-started item it is required.
        slots = item["rounds"] or [{"round": 0, "status": "not_started"}]
        if item["rounds"] and (identifier, 0) in timing:
            slots = [{"round": 0, "status": "preparation"}, *slots]
        for r in slots:
            t = timing.pop((identifier, r["round"]), None)
            rows.append(
                dict(
                    group=arm.group,
                    batch_id=arm.batch_id,
                    item_id=identifier,
                    phase=item["phase"],
                    round=r["round"],
                    run_id=r.get("run_id"),
                    status=r["status"],
                    original_ref=(r.get("evidence") or {}).get("result_ref"),
                    evidence=evidence,
                    human=t.model_dump(exclude={"item_id", "round"}) if t else None,
                    human_seconds=t.seconds if t else None,
                    wait_ms=r.get("wait_ms"),
                    machine_ms=r.get("machine_ms"),
                    tokens=r.get("usage", {}).get("used"),
                    unknown_tokens=r.get("usage", {}).get("unknown"),
                    real_requests=r.get("real_requests"),
                )
            )
        observations.extend(rows)
        human = [r["human_seconds"] for r in rows]
        verdict = _effective_verdict(item)
        items.append(
            dict(
                item_id=identifier,
                phase=item["phase"],
                state=item["state"],
                effective=verdict is not None,
                verdict=verdict or item.get("verdict"),
                truth=truth.get(identifier, "unknown"),
                human_seconds=sum(human) if None not in human else None,
                handoff=item.get("action") == "handoff"
                and item["state"]
                in (
                    "invalid",
                    "not_covered",
                    "unresolved",
                    "blocked",
                ),
            )
        )
    if timing:
        raise RunError("intake_eval_unknown_timing")
    return dict(
        group=arm.group,
        batch_id=arm.batch_id,
        evidence=evidence,
        overall=_counts(items),
        phases={
            phase: _counts([i for i in items if i["phase"] == phase])
            for phase in ("first", "repeat")
        },
        items=items,
        rows=observations,
    )


def compare(design: Design, batches: dict[str, Json]) -> Json:
    basis = None
    arms = []
    for arm in design.arms:
        if arm.batch_id not in batches:
            raise RunError("missing_intake_eval_batch")
        batch = batches[arm.batch_id]
        manifest = [
            tuple(
                row[k]
                for k in (
                    "item_id",
                    "module_ref",
                    "snapshot",
                    "target",
                    "field",
                    "phase",
                    "limits",
                    "entries",
                )
            )
            for row in batch["items"]
        ]
        identities = {row["item_id"] for row in batch["items"]}
        if (
            set(design.truth) - identities
            or len(identities) != batch["total"]
            or len(batch["items"]) != batch["total"]
            or (basis is not None and manifest != basis)
        ):
            raise RunError("unmatched_intake_eval")
        basis = manifest
        arms.append(score_arm(batch, arm, dict(design.truth), design.evidence))
    agent = next(a for a in arms if a["group"] == "agent")
    requests = sum(r["real_requests"] or 0 for r in agent["rows"])
    return dict(
        schema_version=1,
        evidence=design.evidence,
        arms=arms,
        model_requests=requests,
        model_effect_measured=design.evidence == "measured" and requests > 0,
        rule="intake-hb-v1",
    )


async def replay(home: Path, root: Path, design: Design) -> Json:
    batches = {
        arm.batch_id: await render_batch(home, project_id(root), arm.batch_id)
        for arm in design.arms
    }
    return compare(design, batches)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--jsonl", action="store_true", help="Emit one record per item and round")
    parser.add_argument("design", type=Path)
    args = parser.parse_args()
    result = asyncio.run(
        replay(
            args.state_dir,
            args.root,
            Design.model_validate_json(args.design.read_bytes()),
        )
    )
    if args.jsonl:
        for arm in result["arms"]:
            for row in arm["rows"]:
                print(json.dumps(row, ensure_ascii=False))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
