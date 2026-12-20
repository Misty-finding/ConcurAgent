"""Expose only source-locatable entries and current read provenance."""

import re
from collections.abc import Iterable, Mapping
from pathlib import Path

from concuragent.contracts.plan import Receipt
from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import digest, get

from ..study.catalog import Json
from .contracts import ModuleSpec, Proposal

CASE = re.compile(r'^\s*case\s+((?:"[A-Za-z][A-Za-z0-9_-]*"\s*,?\s*)+)\s*->')
MAIN = re.compile(r"\bstatic\s+void\s+main\s*\(")


def entry_view(module: ModuleSpec, sources: Mapping[str, str]) -> tuple[Json, ...]:
    if module.source not in sources:
        return tuple(dict(entry_id=e.entry_id, missing="source_missing") for e in module.entries)
    lines = sources[module.source].splitlines()
    mains = [i for i, line in enumerate(lines, 1) if MAIN.search(line.split("//", 1)[0])]
    cases: dict[str, list[int]] = {}
    if len(mains) == 1:
        for i, line in enumerate(lines[mains[0] :], mains[0] + 1):
            match = CASE.match(line)
            if match:
                for key in re.findall(r'"([^"]+)"', match[1]):
                    cases.setdefault(key, []).append(i)
    return tuple(
        (
            dict(
                entry_id=e.entry_id,
                path=module.source,
                caller="main",
                caller_line=mains[0],
                branch=cases[e.case_key][0],
                unresolved="Trace the selected branch and any shared setup in the current source.",
            )
            if len(cases.get(e.case_key, [])) == 1
            else dict(entry_id=e.entry_id, missing="unmapped_entry_branch")
        )
        for e in module.entries
    )


def current_source(folder: Path, module: ModuleSpec) -> str:
    raw = (folder / "work" / module.source).read_bytes()
    if digest(raw) != module.source_sha:
        raise RunError("source_drift")
    return raw.decode("utf-8")


def verify_selection(
    folder: Path,
    module: ModuleSpec,
    proposal: Proposal,
    history: Iterable[Receipt] | None,
) -> None:
    source = current_source(folder, module)
    view = next(
        (
            e
            for e in entry_view(module, {module.source: source})
            if e["entry_id"] == proposal.entry_id
        ),
        None,
    )
    if view is None:
        raise RunError("entry_not_registered")
    if view.get("missing"):
        raise RunError("entry_material_missing")
    lines = source.splitlines()
    if any(c.end > len(lines) for c in proposal.citations):
        raise RunError("citation_out_of_range")
    name = proposal.field.split(":")[0]
    declaration = re.compile(
        r"^    (?:(?:public|private|protected|final|transient)\s+)*int\s+"
        + re.escape(name)
        + r"\s*;"
    )
    if not any(declaration.match(line.split("//", 1)[0]) for line in lines):
        raise RunError("field_mismatch")
    selected = {i for c in proposal.citations for i in range(c.start, c.end + 1)}
    if view["branch"] not in selected:
        raise RunError("entry_citation_missing")
    field_use = re.compile(r"(?<![\w$])" + re.escape(name) + r"(?![\w$])")
    if not any(field_use.search(lines[i - 1].split("//", 1)[0]) for i in selected):
        raise RunError("field_citation_missing")
    if history is not None:
        read: set[int] = set()
        for r in history:
            if (
                r.tool == "read"
                and r.path == module.source
                and r.before == r.after == module.snapshot
                and r.start is not None
                and r.end is not None
            ):
                if not 1 <= r.start <= r.end <= len(lines) or get(folder / "objects", r.ref) != (
                    "\n".join(lines[r.start - 1 : r.end])
                ):
                    raise RunError("source_mismatch")
                read.update(range(r.start, r.end + 1))
        if not selected <= read:
            raise RunError("citation_not_read")
