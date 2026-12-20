"""服务端区间与驱动收据逐请求配对，扰动与业务证据独立核对。"""

import json
import re
from itertools import combinations
from pathlib import Path
from typing import Literal

from pydantic import Field

from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import digest, get, put

from ..business import maven, oracle, review
from ..contracts import Contract
from . import settlement
from .catalog import Json, encode, lines
from .schedule import Plan


class Sample(Contract):
    attempt_id: str
    scope: str
    contract_hash: str
    slot_id: str
    build: maven.Bundle
    transform_ref: str
    raw_ref: str
    data: oracle.Observation
    hits_ref: str
    decisions_ref: str
    overlap: bool
    verdict: oracle.Status
    elapsed_ms: dict[str, int]
    settlement: Json | None = Field(default=None, exclude_if=lambda v: v is None)


class Result(Contract):
    job_id: str
    snapshot: str
    scenario: Plan
    contract_hash: str
    trials: list[Sample]
    nodes: list[str]
    outcome: Literal["passed", "violated", "invalid", "unknown", "cancelled", "timeout"] = "invalid"
    cleanup: bool = False
    reason: str = ""
    skipped: list[str] = []


def seed(n: int | None) -> str:
    return str(n) if n is not None else "-"


def owner(run: str, job: str, slot: str) -> str:
    return digest(encode([run, job, slot]).encode())[:32]


def intervals(
    slot: Json,
    attempt: str,
    target: str,
    driver: str,
    log: list[str],
    body_hash: str = review.BODY_HASH,
) -> tuple[list[str], bool]:
    head, *rows = driver.strip().splitlines()
    if head.split() != [
        "CA_DRIVER",
        slot["mode"],
        str(slot["width"]),
        seed(slot["driver_seed"]),
        target,
        attempt,
    ]:
        raise RunError("driver_mismatch")
    requests = {}
    for line in log:
        label, owner, uid, tid, start, end, sha, status, actual, uri = line.split()
        if (
            label != "CA_INTERVAL"
            or owner != attempt
            or status != "200"
            or uid in requests
            or not re.fullmatch("[0-9a-f]{32}", uid)
            or actual != seed(slot["cct_seed"])
            or uri != f"/api/v1/gbm/trade/{target}_market_pay_order"
        ):
            raise RunError("server_mismatch")
        requests[uid] = (int(start), int(end), int(tid), sha)
    if len(rows) != 16 or len(requests) != 16:
        raise RunError("incomplete_intervals")
    replies = []
    times = []
    for row in rows:
        uid, code, msg = row.split()
        if uid not in requests:
            raise RunError("invalid_request")
        begin_ns, end_ns, thread, body = requests.pop(uid)
        allowed = {"0000", "0004"} if target == "settlement" else {"0000"}
        if (
            begin_ns >= end_ns
            or thread <= 0
            or body != body_hash
            or code != "200"
            or msg not in allowed
        ):
            raise RunError("invalid_request")
        replies.append(code + " " + msg)
        times.append((begin_ns, end_ns, thread))
    overlaps = [(a, b) for a, b in combinations(times, 2) if max(a[0], b[0]) < min(a[1], b[1])]
    if any(a[2] == b[2] for a, b in overlaps):
        raise RunError("invalid_overlap")
    if slot["mode"] == "serial":
        if overlaps:
            raise RunError("invalid_serial")
    elif max(t[1] for t in times[:8]) > min(t[0] for t in times[8:]):
        raise RunError("invalid_wave")
    return replies, bool(overlaps)


def probes(slot: Json, attempt: str, points: list[Json], log: list[str]) -> tuple[str, str]:
    decisions = []
    hits: dict[str, list[int]] = {r["site_id"]: [] for r in points}
    for line in log:
        label, owner, site, tid, n, actual, action, requested, granted, duration, interrupted = (
            line.split()
        )
        if (
            label != "CA_HIT"
            or owner != attempt
            or site not in hits
            or actual != seed(slot["cct_seed"])
            or interrupted != "false"
        ):
            raise RunError("probe_mismatch")
        hits[site].append(int(n))
        decisions.append(
            dict(
                attempt=owner,
                site=site,
                thread=int(tid),
                seq=int(n),
                seed=slot["cct_seed"],
                decision=action,
                requested=int(requested),
                granted=int(granted),
                elapsed_ns=int(duration),
            )
        )
    for p in points:
        site = p["site_id"]
        numbers = sorted(hits[site])
        if (
            not numbers
            or numbers != list(range(1, len(numbers) + 1))
            or (p["purpose"] == "entry" and len(numbers) != 16)
        ):
            raise RunError("missing_hits")
        total = 0
        active = False
        for row in sorted((d for d in decisions if d["site"] == site), key=lambda d: d["seq"]):
            amount = row["requested"]
            kind = "disabled"
            if p["action"] == "MARK_CCT":
                kind = (
                    "skipped_site_cap"
                    if row["seq"] > 16
                    else (
                        "yield"
                        if amount < 200
                        else "skipped_budget" if total + amount > 8000 else "delay"
                    )
                )
            if (
                not 0 <= amount <= 1000
                or kind == "disabled"
                and amount != 0
                or row["elapsed_ns"] < 0
                or row["thread"] <= 0
                or row["decision"] != kind
                or row["granted"] != (amount if kind == "delay" else 0)
            ):
                raise RunError("invalid_decision")
            total += row["granted"]
            active |= kind in ("delay", "yield")
        if p["action"] == "MARK_CCT" and not active:
            raise RunError("no_perturbation")
    return encode({k: len(v) for k, v in hits.items()}), lines(decisions)


def derive(objects: Path, plan: Plan, slot: Json, attempt: str, raw: Json, save: bool) -> Json:
    if (
        plan.environment.case == "dirty"
        or raw["attempt_id"] != attempt
        or raw["slot_id"] != slot["slot_id"]
        or raw["plan_hash"] != plan.sha
    ):
        raise RunError("invalid_trial_receipt")
    ref = slot["instrumentation_ref"]
    points = [json.loads(r) for r in get(objects, ref).splitlines()] if ref else []
    settling = plan.target == "settlement"
    body_hash = settlement.inputs(raw, attempt) if settling else review.BODY_HASH
    replies, overlap = intervals(
        slot, attempt, plan.target, raw["driver"], raw["intervals"], body_hash
    )
    hits, decisions = probes(slot, attempt, points, raw["hits"])

    def store(body: str) -> str:
        if save:
            return put(objects, body)
        sha = digest(body.encode())
        get(objects, sha)
        return sha

    obs = oracle.Observation(
        mode=slot["mode"],
        responses=replies,
        initial=oracle.state(raw["initial"]),
        actual=oracle.state(raw["final"]),
        replica=raw["replica"],
        stock=raw["stock"],
        reservation=raw["reservation"],
        background_verified=raw["ready"],
        marks=[],
        elapsed_ms=raw["elapsed_ms"],
        diagnostic=raw["diagnostic"],
    )
    if (
        not obs.background_verified
        or obs.diagnostic
        or obs.initial != oracle.EMPTY
        or not obs.actual
        or obs.actual.orders != 1
        or obs.actual.teams != 1
        or obs.actual.locks < 1
        or (obs.stock, obs.reservation) != ("0", "leader")
    ):
        raise RunError("invalid_observation")
    verdict = "passed" if obs.actual == oracle.EXPECTED else "violated"
    extra: Json = {}
    if settling:
        paid = settlement.result(raw, replies)
        extra["settlement"] = paid
        if (paid["complete_delta"], paid["team_status"], paid["notifications"]) != (1, 0, 0):
            verdict = "violated"
    return dict(
        **extra,
        data=obs,
        overlap=overlap,
        verdict=verdict,
        hits_ref=store(hits),
        decisions_ref=store(decisions),
    )
