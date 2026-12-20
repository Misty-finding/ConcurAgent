"""Compute shared instance coverage independently of race verdicts."""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from ..jvm.trace import MEMORY
from ..study.catalog import Json
from .contracts import FrozenPlan, ModuleSpec


@dataclass(frozen=True, slots=True)
class Coverage:
    status: Literal["covered", "not_covered"]
    reason: str
    accesses: int
    threads: int
    instances: int
    reads: int
    writes: int
    evidence: tuple[int, ...]


def assess_coverage(
    plan: FrozenPlan, module: ModuleSpec, verified_events: Iterable[Json]
) -> Coverage:
    name = module.main_class + "." + plan.proposal.field
    groups: dict[int, list[Json]] = defaultdict(list)
    tids = set()
    reads = writes = 0
    for row in verified_events:
        if row["event"] in MEMORY and row["variable"] == name:
            groups[row["object_id"]].append(row)
            tids.add(row["thread_id"])
            reads += row["event"] == "READ"
            writes += row["event"] == "WRITE"
    for group in groups.values():
        writer = next((r for r in group if r["event"] == "WRITE"), None)
        if writer:
            other = next((r for r in group if r["thread_id"] != writer["thread_id"]), None)
            if other:
                pair = tuple(sorted((writer["sequence"], other["sequence"])))
                return Coverage(
                    "covered",
                    "shared_access_with_write",
                    reads + writes,
                    len(tids),
                    len(groups),
                    reads,
                    writes,
                    pair,
                )
    reason = (
        "no_target_access"
        if not groups
        else (
            "single_thread"
            if len(tids) == 1
            else "no_write" if not writes else "no_shared_instance_with_write"
        )
    )
    return Coverage(
        "not_covered", reason, reads + writes, len(tids), len(groups), reads, writes, ()
    )
