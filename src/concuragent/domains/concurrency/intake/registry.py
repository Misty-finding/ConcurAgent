"""Trust only audited sample and registration bytes from a repository checkout."""

from pathlib import Path

from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import digest, put
from concuragent.workspace.copy import materialize

from ..build import profile
from ..jvm import tools
from .contracts import ModuleSpec, Scope
from .evidence import Toolchain
from .plan import canonical

REGISTRY = {
    "jvm-demo": (
        "docs/intake/threadcase.json",
        "src/concuragent/domains/concurrency/jvm/ThreadCase.java",
        "2d349a7030611f3fbce88ad61b6ed593c15915f6799388ebbf08468813faf444",
    ),
    "scorebook": (
        "tests/fixtures/intake/scorebook.json",
        "tests/fixtures/intake/ScoreBook.java",
        "bc74295a9b6f22217c17cefa1555fa3225f4d716cb6a755a45915b52463f402d",
    ),
}
PREVIEW = "intake-plan-only-v1"


def verify_registration(module: ModuleSpec) -> str:
    ref = digest(canonical(module).encode())
    if module.module_id not in REGISTRY or REGISTRY[module.module_id][2] != ref:
        raise RunError("unregistered_module")
    return ref


def registration(root: Path, module_ref: str) -> tuple[ModuleSpec, bytes]:
    for record, source, registered_ref in REGISTRY.values():
        if registered_ref != module_ref:
            continue
        try:
            module = ModuleSpec.model_validate_json((root / record).read_bytes())
            raw = (root / source).read_bytes()
        except (OSError, ValueError) as exc:
            raise RunError("module_material_missing") from exc
        if verify_registration(module) != module_ref or digest(raw) != module.source_sha:
            raise RunError("source_drift")
        return module, raw
    raise RunError("unregistered_module")


def current_toolchain() -> Toolchain:
    if not tools.AGENT.is_file():
        raise RunError("agent_missing")
    engine = tools.engine(tools.ENGINE)
    if not engine:
        raise RunError("engine_missing")
    return Toolchain(
        schema_version=1,
        image=profile("docker").image,
        agent=digest(tools.AGENT.read_bytes()),
        engine=engine,
    )


def prepare(root: Path, folder: Path, module_ref: str, preview: bool) -> tuple[ModuleSpec, str]:
    module, source = registration(root, module_ref)
    toolchain = PREVIEW if preview else canonical(current_toolchain())
    objects = folder / "objects"
    work = folder / "work"
    work.mkdir(parents=True)
    objects.mkdir()
    (work / module.source).write_bytes(source)
    if materialize(work) != module.snapshot:
        raise RunError("source_drift")
    put(objects, canonical(module))
    scope = Scope(
        schema_version=1,
        run_id=folder.name,
        snapshot=module.snapshot,
        toolchain_ref=put(objects, toolchain),
    )
    return module, put(objects, canonical(scope))
