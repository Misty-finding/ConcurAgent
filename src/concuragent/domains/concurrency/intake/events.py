"""Verify the closed, direct-thread evidence profile before reaching HB analysis."""

import re
from collections import Counter

from ..jvm.trace import MEMORY, require, verified_header
from ..study.catalog import Json
from .contracts import ModuleSpec


def verify_events(
    files: dict[str, str],
    attempt: str,
    module: ModuleSpec,
    original: str,
    fields: dict[str, int],
    source: str,
) -> list[Json]:
    rows, locs = verified_header(
        files, attempt, module.main_class.replace(".", "/"), original, module.max_events, 512
    )
    loc_pattern = re.compile(
        rf"{re.escape(module.main_class)}#([^@]+)@{re.escape(module.source)}:([0-9]+)"
    )
    source_lines = source.splitlines()
    seq: Counter[int] = Counter()
    forks: dict[int, int] = {}
    joined: set[int] = set()
    monitors: dict[int, tuple[int, int]] = {}
    main = rows[0]["thread_id"]
    for step, row in enumerate(rows, 1):
        require(
            all(
                type(row[k]) is int and row[k] > 0
                for k in ("sequence", "thread_sequence", "thread_id", "object_id", "location")
            )
            and type(row["target_thread"]) is int
            and isinstance(row["event"], str)
            and isinstance(row["variable"], str),
        )
        tid, obj, event = row["thread_id"], row["object_id"], row["event"]
        target, var = row["target_thread"], row["variable"]
        seq[tid] += 1
        require(row["sequence"] == step and row["thread_sequence"] == seq[tid], "sequence_gap")
        require((tid == main or tid in forks) and tid not in joined, "thread_gap")
        match = loc_pattern.fullmatch(locs[str(row["location"])])
        require(match is not None and 1 <= int(match[2]) <= len(source_lines), "unmapped")
        assert match is not None
        line = int(match[2])
        row.update(method=match[1], line=line)
        statement = source_lines[line - 1].split("//", 1)[0]
        if event in MEMORY:
            owner, _, field = var.rpartition(".")
            require(
                owner == module.main_class
                and field in fields
                and not fields[field] & 0x0048
                and target == 0,
                "field_mismatch",
            )
            require(
                re.search(r"\b" + re.escape(field.split(":")[0]) + r"\b", statement), "unmapped"
            )
        elif event == "FORK":
            require(
                tid == main
                and target > 0
                and target != main
                and target not in forks
                and obj not in forks.values()
                and not var
                and ".start(" in statement,
                "thread_gap",
            )
            forks[target] = obj
        elif event == "JOIN":
            require(
                tid == main
                and forks.get(target) == obj
                and target not in joined
                and target in seq
                and var == "thread"
                and ".join(" in statement,
                "thread_gap",
            )
            joined.add(target)
        elif event in ("ACQUIRE", "RELEASE"):
            require(not var and target == 0, "monitor_gap")
            holder, depth = monitors.get(obj, (tid, 0))
            require(holder == tid and (event != "RELEASE" or depth > 0), "monitor_gap")
            depth += 1 if event == "ACQUIRE" else -1
            if depth:
                monitors[obj] = (tid, depth)
            else:
                del monitors[obj]
            # The independent HB implementation models one acquisition per interval.
            require(depth <= 1, "unsupported_reentrant_monitor")
        else:
            raise ValueError("unsupported_event")
    require(forks.keys() == joined, "thread_gap")
    require(not monitors, "monitor_gap")
    return rows
