"""审批边界：确定性生成每变体一次的点表及逐槽执行上限。"""

import json
from pathlib import Path
from typing import Literal

from pydantic import Field

from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import digest, get
from concuragent.workspace.copy import materialize

from ..business import contract
from ..contracts import Capture, Contract
from ..jvm import tools
from . import catalog
from .catalog import Json, encode, lines

ASSETS = Path(__file__).parent
VARIANTS = ("observation", "perturb_lock", "perturb_entry")


class File(Contract):
    name: str
    sha: str
    size: int
    count: int


class Plan(Contract):
    schema_version: Literal[2] = 2
    run_id: str
    snapshot: str
    study_ref: str
    environment: contract.Business
    target: Literal["lock", "settlement"]
    templates: str
    seeds: tuple[int, ...]
    repeats: int
    driver_seed: int | None
    variants: dict[str, File]
    matrix: File
    slots: int
    requests: Literal[16] = 16
    threads: Literal[8] = 8
    stop: Literal["confirmed_or_invalid"] = "confirmed_or_invalid"
    cap: Literal[16] = 16
    delay_budget_us: Literal[8000] = 8000
    capture: Capture | None = Field(default=None, exclude_if=lambda v: v is None)
    setup: Literal["lock-one-then-settle-v1"] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )

    @property
    def sha(self) -> str:
        return digest(self.model_dump_json().encode())


def templates() -> str:
    return digest(
        "".join(f.name + digest(f.read_bytes()) for f in sorted(ASSETS.glob("*.java"))).encode()
    )


def choices(rows: list[Json], variant: str) -> list[Json]:
    if variant not in VARIANTS:
        raise RunError("invalid_variant")
    selected = []
    for purpose in ("entry", "lock"):
        hits = [s for s in rows if s["purpose"] == purpose and s["side"] == "before"]
        if len(hits) != 1:
            raise RunError("ambiguous_probe")
        site = hits[0]
        cct = variant == "perturb_" + purpose
        action = "MARK_CCT" if cct else "MARK"
        if action not in site["allowed_actions"]:
            raise RunError("action_forbidden")
        selected.append(
            {
                **site,
                "variant": variant,
                "action": action,
                "template_id": action.lower() + "-v1",
                "reason": ("验证有界调度对路径的影响" if cct else "观察语句是否到达"),
                "hypothesis_ref": "H1",
            }
        )
    return sorted(selected, key=lambda r: (r["path"], r["start"], r["side"]))


def slots(
    variants: dict[str, File],
    seeds: tuple[int, ...],
    repeats: int,
    driver: int | None,
    capture: Capture | None = None,
) -> list[Json]:
    values = seeds if driver is None else (*seeds, driver)
    if (
        type(repeats) is not int
        or not 1 <= repeats <= 2
        or len(seeds) > 3
        or len(set(seeds)) != len(seeds)
        or any(type(n) is not int or not 0 <= n < 2**31 for n in values)
    ):
        raise RunError("invalid_schedule")
    out: list[Json] = []
    for variant in ["plain", *variants]:
        for seed in (seeds if variant.startswith("perturb_") else (None,)):
            for rep in range(1, repeats + 1):
                pair = f"{variant}-{seed}-{rep}"
                for mode, width in (("serial", 1), ("parallel", 8)):
                    out.append(
                        dict(
                            variant=variant,
                            pair_id=pair,
                            slot_id=pair + "-" + mode,
                            mode=mode,
                            width=width,
                            driver_seed=driver,
                            cct_seed=seed,
                            requests=16,
                            replicate_index=rep,
                            collect_jvm=False,
                            instrumentation_ref=(
                                variants[variant].sha if variant in variants else None
                            ),
                        )
                    )
    if capture:
        if variants or seeds or capture.target != "service":
            raise RunError("invalid_schedule")
        out += [
            dict(r, collect_jvm=True, pair_id=r["pair_id"] + "-jvm", slot_id=r["slot_id"] + "-jvm")
            for r in out
        ]
    return out


def file(name: str, body: str) -> File:
    return File(
        name=name, sha=digest(body.encode()), size=len(body.encode()), count=body.count("\n")
    )


def generate(
    study: Json,
    study_ref: str,
    env: contract.Business,
    target: Literal["lock", "settlement"],
    seeds: tuple[int, ...],
    repeats: int,
    driver: int | None,
    sites: list[Json],
    template_hash: str,
    capture: Capture | None = None,
) -> tuple[Plan, dict[str, str]]:
    bodies = {}
    variants = {}
    if target == "settlement" and (seeds or env.case == "injected"):
        raise RunError("invalid_schedule")
    if seeds:
        for variant in VARIANTS:
            name = f"variants/{variant}/instrumentation-plan.jsonl"
            bodies[name] = lines(choices(sites, variant))
            variants[variant] = file(name, bodies[name])
    rows = slots(variants, seeds, repeats, driver, capture)
    name = "trial-matrix.jsonl"
    bodies[name] = lines(rows)
    plan = Plan(
        run_id=study["run_id"],
        snapshot=study["snapshot"],
        study_ref=study_ref,
        environment=env,
        target=target,
        templates=template_hash,
        seeds=seeds,
        repeats=repeats,
        driver_seed=driver,
        variants=variants,
        matrix=file(name, bodies[name]),
        slots=len(rows),
        capture=capture,
        setup="lock-one-then-settle-v1" if target == "settlement" else None,
    )
    return plan, bodies


def inputs(folder: Path, study_ref: str, target: str) -> tuple[Json, list[Json]]:
    study = json.loads(get(folder / "objects", study_ref))
    structure = catalog.lookup(folder, folder.name, study, "site_id")["structure"]
    if structure["entry"] != target + "MarketPayOrder":
        raise RunError("plan_drift")
    raw = catalog.read(folder, "probe-catalog.jsonl", study["refs"]["probe-catalog.jsonl"])
    return study, [json.loads(r) for r in raw.splitlines()]


def freeze(
    folder: Path,
    study_ref: str,
    env: contract.Business,
    target: Literal["lock", "settlement"],
    seeds: tuple[int, ...],
    repeats: int,
    driver: int | None,
    collect: bool = False,
) -> Plan:
    study, sites = inputs(folder, study_ref, target)
    # 摘要只证明所引用的字节未变，不能证明目录中的行列来自本次源码。
    structure, actual = catalog.analyze(folder / "work", study["snapshot"], target == "settlement")
    structure["run_id"] = folder.name
    if (
        lines(actual) != lines(sites)
        or digest(encode(structure).encode()) != study["refs"]["concurrency-structure.json"]
    ):
        raise RunError("probe_drift")
    plan, bodies = generate(
        study,
        study_ref,
        env,
        target,
        seeds,
        repeats,
        driver,
        sites,
        templates(),
        tools.freeze("service", env.runtime) if collect else None,
    )
    for name, body in bodies.items():
        catalog.freeze(folder, name, body)
    catalog.freeze(folder, "trial-plan.json", plan.model_dump_json())
    return plan


def archived(folder: Path, sha: str) -> Plan:
    """只读复核已批准的字节和依赖链；历史报告不要求本机仍有构建环境。"""
    raw = catalog.read(folder, "trial-plan.json", sha)
    try:
        plan = Plan.model_validate_json(raw)
        if plan.run_id != folder.name:
            raise RunError("plan_drift")
        study, sites = inputs(folder, plan.study_ref, plan.target)
        expected, bodies = generate(
            study,
            plan.study_ref,
            plan.environment,
            plan.target,
            plan.seeds,
            plan.repeats,
            plan.driver_seed,
            sites,
            plan.templates,
            plan.capture,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise RunError("plan_drift") from exc
    if raw != expected.model_dump_json():
        raise RunError("plan_drift")
    for name, body in bodies.items():
        if catalog.read(folder, name, digest(body.encode())) != body:
            raise RunError("plan_drift")
    return plan


def load(folder: Path, sha: str) -> Plan:
    plan = archived(folder, sha)
    if plan.templates != templates():
        raise RunError("plan_drift")
    work = folder / "work"
    if work.is_symlink() or work.is_junction() or materialize(work) != plan.snapshot:
        raise RunError("stale_workspace")
    return plan


def matrix(plan: Plan, folder: Path | None = None) -> list[Json]:
    expected = slots(plan.variants, plan.seeds, plan.repeats, plan.driver_seed, plan.capture)
    if folder is None:
        return expected
    raw = catalog.read(folder, "trial-matrix.jsonl", plan.matrix.sha)
    if raw != lines(expected):
        raise RunError("plan_drift")
    return [json.loads(line) for line in raw.splitlines()]
