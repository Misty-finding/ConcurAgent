"""Write and verify immutable, run-scoped intake plans."""

import json
from pathlib import Path

from pydantic import BaseModel

from concuragent.contracts.run import RunError
from concuragent.contracts.tools import ReadError
from concuragent.policy.paths import resolve_source
from concuragent.storage.artifacts import digest, get, put
from concuragent.workspace.copy import materialize

from .contracts import FrozenPlan, ModuleSpec, Proposal, Scope


def canonical(value: BaseModel) -> str:
    return json.dumps(
        value.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def load[Model: BaseModel](objects: Path, ref: str, model: type[Model]) -> Model:
    try:
        raw = get(objects, ref)
        value = model.model_validate_json(raw)
    except ValueError as exc:
        raise RunError("invalid_artifact") from exc
    if canonical(value) != raw:
        raise RunError("noncanonical_artifact")
    return value


def validate_inputs(work: Path, scope: Scope, module: ModuleSpec, proposal: Proposal) -> None:
    if work.name != "work" or work.parent.name != scope.run_id or _linked(work, work.parent):
        raise RunError("scope_mismatch")
    try:
        source = resolve_source(work, module.source)
        if {path.name for path in work.iterdir()} != {module.source}:
            raise RunError("source_drift")
        if materialize(work) != scope.snapshot or module.snapshot != scope.snapshot:
            raise RunError("source_drift")
        raw = source.read_bytes()
        if digest(raw) != module.source_sha:
            raise RunError("source_drift")
        lines = len(raw.decode("utf-8").splitlines())
    except (OSError, ValueError, ReadError) as exc:
        raise RunError("source_drift") from exc
    if proposal.entry_id not in {entry.entry_id for entry in module.entries}:
        raise RunError("entry_not_registered")
    if any(c.end > lines for c in proposal.citations):
        raise RunError("citation_out_of_range")


def _linked(*paths: Path) -> bool:
    return any(p.is_symlink() or p.is_junction() for p in paths)


def objects_for(folder: Path, run_id: str) -> Path:
    objects = folder / "objects"
    if folder.name != run_id or _linked(folder, objects) or not objects.is_dir():
        raise RunError("scope_mismatch")
    return objects


def freeze(folder: Path, scope: Scope, module: ModuleSpec, proposal: Proposal) -> str:
    objects = objects_for(folder, scope.run_id)
    validate_inputs(folder / "work", scope, module, proposal)
    module_ref = put(objects, canonical(module))
    return put(
        objects,
        canonical(
            FrozenPlan(
                schema_version=1,
                scope=scope,
                module_ref=module_ref,
                proposal=proposal,
            )
        ),
    )


def load_frozen(folder: Path, scope: Scope, plan_ref: str) -> FrozenPlan:
    objects = objects_for(folder, scope.run_id)
    plan = load(objects, plan_ref, FrozenPlan)
    if plan.scope.run_id != scope.run_id or plan.scope.snapshot != scope.snapshot:
        raise RunError("scope_mismatch")
    if plan.scope.toolchain_ref != scope.toolchain_ref:
        raise RunError("toolchain_drift")
    validate_inputs(
        folder / "work", scope, load(objects, plan.module_ref, ModuleSpec), plan.proposal
    )
    return plan
