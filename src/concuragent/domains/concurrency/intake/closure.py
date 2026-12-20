"""Check the observable instruction pattern of the audited single-class profile."""

import re
from collections.abc import Sequence

from ..jvm.trace import require
from ..study.catalog import Json
from .contracts import ModuleSpec
from .views import entry_view

METHOD = re.compile(r"^    (?:(?:public|private|protected|static|final) )*void (\w+)\(")
REFERENCE = re.compile(r"\b\w+::(\w+)")
DIRECT = re.compile(r"\b\w+\.(\w+)\(\)\s*;")
CALL = re.compile(r"^\s*(\w+)\(\);\s*$")
READ = re.compile(r"^\s*int\s+\w+\s*=\s*(\w+);\s*$")
WRITE = re.compile(r"^\s*(\w+)\s*=\s*\w+\s*\+\s*1;\s*$")


def _signature(
    methods: dict[str, list[tuple[int, str]]],
    name: str,
    field: str,
    depth: int = 0,
) -> list[tuple[str, str, int | None]]:
    body = methods.get(name, ())
    require(body and depth < 2, "unclosed_execution")
    guards = [line for line, text in body if text.strip() == "synchronized (this) {"]
    if guards:
        calls = [m[1] for _, text in body if (m := CALL.fullmatch(text))]
        require(len(guards) == len(calls) == 1, "unclosed_execution")
        return [
            ("ACQUIRE", name, None),
            *_signature(methods, calls[0], field, depth + 1),
            ("RELEASE", name, None),
        ]
    reads = [line for line, text in body if (m := READ.fullmatch(text)) and m[1] == field]
    writes = [line for line, text in body if (m := WRITE.fullmatch(text)) and m[1] == field]
    require(len(reads) == len(writes) == 1 and reads[0] < writes[0], "unclosed_execution")
    return [("READ", name, reads[0]), ("WRITE", name, writes[0])]


def _check_accesses(rows: Sequence[Json], expected: list[tuple[str, str, int | None]]) -> None:
    require(len(rows) == len(expected), "unclosed_execution")
    objects = {r["object_id"] for r in rows}
    require(len(objects) == 1, "unclosed_execution")
    for row, (event, name, line) in zip(rows, expected, strict=True):
        require(
            row["event"] == event
            and row["method"].split("(", 1)[0] == name
            and (line is None or row["line"] == line),
            "unclosed_execution",
        )


def verify_closure(
    rows: list[Json],
    source: str,
    module: ModuleSpec,
    entry_id: str,
    field: str,
) -> None:
    """Verify that worker and monitor events didn't disappear from an otherwise complete file.

    The registered source hashes limit this checker to reviewed control flow. Unrecognized
    syntax or a changing profile needs a new checker; trace order alone cannot supply edges.
    """
    entry = next(
        (
            e
            for e in entry_view(module, {module.source: source})
            if e["entry_id"] == entry_id and "branch" in e
        ),
        None,
    )
    require(entry is not None, "unclosed_execution")
    assert entry is not None
    lines = [s.split("//", 1)[0] for s in source.splitlines()]
    methods: dict[str, list[tuple[int, str]]] = {}
    current = None
    for i, text in enumerate(lines, 1):
        if match := METHOD.match(text):
            require(match[1] not in methods, "unclosed_execution")
            current = match[1]
            methods[current] = []
        elif text == "    }":
            current = None
        elif current:
            methods[current].append((i, text))
    branch = lines[entry["branch"] - 1]
    field_name = field.split(":")[0]
    forks = [r for r in rows if r["event"] == "FORK"]
    if "return;" in branch:
        names = DIRECT.findall(branch)
        require(not forks and bool(names), "unclosed_execution")
        expected = [item for name in names for item in _signature(methods, name, field_name)]
        _check_accesses(rows, expected)
        return
    names = REFERENCE.findall(branch)
    if not names:
        names = REFERENCE.findall("\n".join(lines[entry["caller_line"] - 1 : entry["branch"] - 1]))
    require(len(names) == len(forks) == 2, "unclosed_execution")
    start_sites = [i for i, text in methods["main"] if re.search(r"\.start\(\)\s*;", text)]
    require([r["line"] for r in forks] == start_sites, "unclosed_execution")
    for fork, name in zip(forks, names, strict=True):
        worker = [r for r in rows if r["thread_id"] == fork["target_thread"]]
        _check_accesses(worker, _signature(methods, name, field_name))
