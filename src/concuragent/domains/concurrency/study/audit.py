"""只读复核冻结的锁单矩阵、每槽原件与配对覆盖。"""

import json
import re
from pathlib import Path

from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import get

from ..business import review
from ..jvm import service
from . import observe, schedule
from .catalog import Json


def _transform(objects: Path, plan: schedule.Plan, variant: str, ref: str) -> list[str]:
    applied = json.loads(get(objects, ref))
    maps = json.loads(get(objects, applied["locmap_ref"]))
    diff = get(objects, applied["diff_ref"])
    info = plan.variants.get(variant)
    points = [json.loads(line) for line in get(objects, info.sha).splitlines()] if info else []
    if (
        applied["schema_version"] != 1
        or applied["plan_hash"] != plan.sha
        or applied["variant"] != variant
        or len(maps) != len(points)
        or bool(diff) != bool(points)
        or (not points and applied["output"] != plan.snapshot)
        or {f["path"]: f["before"] for f in applied["files"]}
        != {p["path"]: p["source_sha256"] for p in points}
    ):
        raise RunError("transform_mismatch")
    for p, mapped in zip(points, maps, strict=True):
        if (
            mapped["original"] != p["range"]
            or mapped["status"] != "applied"
            or any(mapped[k] != p[k] for k in ("site_id", "path", "action", "anchor_sha256"))
            or mapped["mapped"][0] != mapped["synthetic"] + 1
            or f'{p["site_id"]}:{p["action"]}' not in diff
        ):
            raise RunError("transform_mismatch")
    return [ref, applied["locmap_ref"], applied["diff_ref"]]


def check_sample(
    objects: Path, job: str, plan: schedule.Plan, slot: Json, sample: observe.Sample
) -> set[str]:
    key = slot["slot_id"]
    attempt = observe.owner(plan.run_id, job, key)
    raw = json.loads(get(objects, sample.raw_ref))
    if (
        sample.slot_id != key
        or sample.attempt_id != attempt
        or sample.contract_hash != plan.sha
        or sample.scope != review.PROJECT.namespace(plan.run_id, attempt)
        or raw["scope"] != sample.scope
        or raw["jar_hash"] != sample.build.sha
        or raw["build_key"] != sample.build.key
        or raw["transform_ref"] != sample.transform_ref
        or not all(re.fullmatch("[a-f0-9]{64}", s) for s in (sample.build.key, sample.build.sha))
    ):
        raise RunError("invalid_trial_receipt")
    facts = observe.derive(objects, plan, slot, attempt, raw, False)
    if any(getattr(sample, k) != v for k, v in facts.items()):
        raise RunError("assertion_mismatch")
    return {line.split()[2] for line in raw["intervals"]}


def inspect(objects: Path, result: observe.Result) -> Json:
    try:
        return _inspect(objects, result)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OSError) as exc:
        raise RunError("invalid_evidence") from exc


def _inspect(objects: Path, result: observe.Result) -> Json:
    plan = schedule.archived(objects.parent, result.contract_hash)
    if (
        plan != result.scenario
        or plan.snapshot != result.snapshot
        or not re.fullmatch("[a-f0-9]{32}", result.job_id)
    ):
        raise RunError("experiment_mismatch")
    rows = schedule.matrix(plan, objects.parent)
    if [s.slot_id for s in result.trials] + result.skipped != [r["slot_id"] for r in rows]:
        raise RunError("matrix_coverage")
    refs = [plan.sha, plan.study_ref, plan.matrix.sha, *(v.sha for v in plan.variants.values())]
    builds: dict[str, tuple[str, str, str]] = {}
    ids: set[str] = set()
    pairs: list[Json] = []
    captures = []
    confirmed = False
    baseline_failed = False
    job = objects.parent / "jobs" / result.job_id
    for i, row in enumerate(rows):
        if row["mode"] == "serial":
            pairs.append(
                dict(
                    pair_id=row["pair_id"],
                    variant=row["variant"],
                    collect_jvm=row["collect_jvm"],
                    cct_seed=row["cct_seed"],
                    replicate_index=row["replicate_index"],
                    executed=0,
                    overlap=False,
                    verdict="skipped",
                    reason=result.reason or "confirmed",
                    hits=0,
                    perturbations=0,
                )
            )
        if i >= len(result.trials):
            continue
        if confirmed or baseline_failed:
            raise RunError("matrix_stop")
        sample = result.trials[i]
        key = row["slot_id"]
        for suffix in (".started", ".done"):
            receipt = job / (key + suffix)
            if (
                receipt.is_symlink()
                or not receipt.is_file()
                or receipt.read_text("ascii") != sample.attempt_id
            ):
                raise RunError("missing_cleanup")
        if (job / (key + ".json")).read_bytes() != sample.model_dump_json().encode():
            raise RunError("invalid_trial_receipt")
        current = check_sample(objects, result.job_id, plan, row, sample)
        if row["collect_jvm"]:
            raw = json.loads(get(objects, sample.raw_ref))
            capture = service.review(objects, sample.attempt_id, raw.get("trace", {}))
            captures.append(capture)
            # 依赖索引来自不可变的服务观测；缺块只降级采集质量，不改业务证据链。
            refs.extend(raw.get("trace", {}).values())
        if ids.intersection(current):
            raise RunError("duplicate_request")
        ids.update(current)
        variant = row["variant"]
        build = (sample.build.key, sample.build.sha, sample.transform_ref)
        if variant not in builds:
            if any(b[0] == build[0] or b[1] == build[1] for b in builds.values()):
                raise RunError("build_mismatch")
            refs.extend(_transform(objects, plan, variant, sample.transform_ref))
            builds[variant] = build
        if builds[variant] != build:
            raise RunError("build_mismatch")
        refs.extend((sample.raw_ref, sample.hits_ref, sample.decisions_ref))
        pair = pairs[-1]
        pair["executed"] += 1
        pair["hits"] += sum(json.loads(get(objects, sample.hits_ref)).values())
        pair["perturbations"] += sum(
            json.loads(d)["decision"] in {"yield", "delay"}
            for d in get(objects, sample.decisions_ref).splitlines()
        )
        if row["mode"] == "serial":
            baseline_failed = sample.verdict != "passed"
            pair["verdict"] = "invalid" if baseline_failed else "incomplete"
        else:
            pair.update(
                verdict=sample.verdict,
                overlap=sample.overlap,
                reason="" if sample.overlap else "no_server_overlap",
            )
            hits = [p for p in pairs if p["verdict"] == "violated" and p["overlap"]]
            confirmed = (
                len(hits) >= 2
                and plan.driver_seed is None
                and any(p["variant"] == "plain" and not p["collect_jvm"] for p in hits)
            )
    if result.outcome in {"passed", "violated"}:
        violated = any(p["verdict"] == "violated" for p in pairs)
        if (
            not result.cleanup
            or result.reason
            or baseline_failed
            or (result.skipped and not confirmed)
            or (result.outcome == "violated") != violated
            or not result.trials
            or result.nodes[-1:] != ["E14"]
        ):
            raise RunError("matrix_coverage")
    return dict(
        pairs=pairs,
        captures=captures,
        confirmed=confirmed and result.outcome == "violated",
        input_refs=list(dict.fromkeys(refs)),
    )
