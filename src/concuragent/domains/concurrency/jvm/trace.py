"""闭合的直接线程样例。文件顺序仅用于校验观测，不直接作为 HB 边。"""

import json
import re
from collections import Counter, defaultdict

from concuragent.contracts.run import RunError

from ..study.catalog import Json

FILES = ("jvm-collector.json", "transform.json", "jvm-locations.json", "jvm-events.jsonl")
MEMORY = {"READ", "WRITE"}
VOLATILE = {"VOLATILE_READ", "VOLATILE_WRITE"}


def require(ok: object, reason: str = "incomplete_trace") -> None:
    if not ok:
        raise RunError(reason)


def verified_header(
    files: dict[str, str],
    attempt: str,
    owner: str,
    original: str,
    limit: int,
    max_rows: int,
) -> tuple[list[Json], dict[str, str]]:
    manifest = json.loads(files[FILES[0]])
    (loaded,) = json.loads(files[FILES[1]])
    locs = json.loads(files[FILES[2]])
    raw = files[FILES[3]]
    require(
        manifest["attempt"] == attempt
        and manifest["schema_version"] == 1
        and manifest["pid"] > 0
        and manifest["model"] == "jvm_scoped_v1",
        "wrong_collector",
    )
    require(
        manifest["complete"] is True
        and not manifest["gaps"]
        and not manifest["dropped"]
        and manifest["max_events"] == limit
        and 0 < manifest["events"] <= min(max_rows, limit)
        and manifest["bytes"] == len(raw.encode())
        and raw.endswith("\n"),
        "incomplete_trace",
    )
    require(
        loaded["class"] == owner
        and loaded["loader"] > 0
        and loaded["before"] == original
        and re.fullmatch("[0-9a-f]{64}", loaded["after"])
        and original != loaded["after"],
        "class_mismatch",
    )
    rows = [json.loads(line) for line in raw.splitlines()]
    require(manifest["events"] == len(rows))
    return rows, locs


def validate(
    files: dict[str, str], attempt: str, case: str, source: str, original: str
) -> list[Json]:
    rows, locs = verified_header(
        files, attempt, "sample/ThreadCase", original, 1 if case == "limited" else 4096, 128
    )
    seq: Counter[int] = Counter()
    forks: dict[int, int] = {}
    joins: set[int] = set()
    locks: dict[int, int] = {}
    regions: dict[int, int] = {}
    main = rows[0]["thread_id"]
    for i, r in enumerate(rows, 1):
        tid, obj, kind, target = r["thread_id"], r["object_id"], r["event"], r["target_thread"]
        require(
            all(
                type(r[k]) is int and r[k] > 0
                for k in ("sequence", "thread_id", "object_id", "thread_sequence", "location")
            )
        )
        seq[tid] += 1
        require(r["sequence"] == i and r["thread_sequence"] == seq[tid], "sequence_gap")
        require((tid == main or tid in forks) and tid not in joins, "thread_gap")
        match = re.fullmatch(
            r"sample\.ThreadCase#([^@]+)@ThreadCase.java:(\d+)", locs[str(r["location"])]
        )
        if not match:
            raise RunError("unmapped")
        line = int(match[2])
        require(1 <= line <= len(source.splitlines()) or kind == "BEGIN", "unmapped")
        r.update(method=match[1], line=line)
        if kind not in ("FORK", "JOIN"):
            require(target == 0, "thread_gap")
        if kind not in MEMORY | VOLATILE:
            require(r["variable"] == ("thread" if kind == "JOIN" else ""), "sync_mismatch")
        if kind == "FORK":
            require(
                target > 0 and target != main and target not in forks and obj not in forks.values(),
                "thread_gap",
            )
            forks[target] = obj
        elif kind == "JOIN":
            require(
                target in seq and forks.get(target) == obj and target not in joins, "thread_gap"
            )
            joins.add(target)
        elif kind == "ACQUIRE":
            require(obj not in locks, "monitor_gap")
            locks[obj] = tid
        elif kind == "RELEASE":
            require(locks.pop(obj, None) == tid, "monitor_gap")
        elif kind in {"BEGIN", "END"}:
            require(case == "region" and match[1] == "update(Z)V", "undeclared_region")
            if kind == "BEGIN":
                require(tid not in regions)
                regions[tid] = obj
            else:
                require(regions.pop(tid, None) == obj, "region_gap")
        elif kind in MEMORY | VOLATILE:
            expected = "value:I" if kind in MEMORY else "published:Z"
            statement = source.splitlines()[line - 1].strip()
            if kind == "WRITE":
                require("value = " in statement and "previous = value" not in statement, "unmapped")
            if kind == "READ" and tid != main:
                require(statement == "int previous = value;", "unmapped")
            require(
                r["variable"] == "sample.ThreadCase." + expected
                and expected.split(":")[0] in source.splitlines()[line - 1],
                "field_mismatch",
            )
        else:
            raise RunError("unsupported_event")
    require(len(forks) == (1 if case == "region" else 2) and set(forks) == joins, "thread_gap")
    require(not locks and not regions, "unbalanced_trace")
    # 完整线程序号不保证每一条监测指令都存在；按已审样例核对预期访问和同步。
    by_thread = [[r for r in rows if r["thread_id"] == tid] for tid in forks]
    signatures = sorted(tuple(r["event"] for r in group) for group in by_thread)
    if case != "region":
        require(
            [r["event"] for r in rows if r["thread_id"] == main]
            == ["FORK", "FORK", "JOIN", "JOIN", "READ", "READ"],
            "thread_gap",
        )
    if case in {"plain", "distinct", "monitor"}:
        for group in by_thread:
            require(
                len({r["object_id"] for r in group}) == 1
                and all(r["method"] == "increment()V" for r in group if r["event"] in MEMORY),
                "field_mismatch",
            )
        require(
            len({group[0]["object_id"] for group in by_thread}) == (2 if case == "distinct" else 1),
            "object_mismatch",
        )
    rw = ("READ", "WRITE")
    if case == "monitor":
        require(
            signatures == [("ACQUIRE", *rw, "RELEASE")] * 2
            and len({r["object_id"] for group in by_thread for r in group}) == 1,
            "monitor_gap",
        )
    elif case == "publication":
        require(len({r["object_id"] for group in by_thread for r in group}) == 1, "volatile_gap")
        require(
            signatures
            in [
                sorted([("WRITE", "VOLATILE_WRITE"), ("VOLATILE_READ",)]),
                sorted([("WRITE", "VOLATILE_WRITE"), ("VOLATILE_READ", "WRITE")]),
            ],
            "volatile_gap",
        )
    elif case == "region":
        require(
            len({r["object_id"] for r in rows if r["event"] not in ("FORK", "JOIN")}) == 1,
            "region_gap",
        )
        require(
            [r["event"] for r in rows]
            == [
                "BEGIN",
                "READ",
                "FORK",
                "BEGIN",
                "READ",
                "WRITE",
                "END",
                "JOIN",
                "WRITE",
                "END",
                "READ",
            ],
            "region_gap",
        )
    else:
        require(signatures == [rw, rw], "access_gap")
    return rows


def projection(rows: list[Json], regions: bool = False) -> tuple[str, list[int]]:
    output = []
    mapping = []
    fields: dict[tuple[int, str], int] = {}
    released: dict[tuple[int, str], list[str]] = defaultdict(list)
    for r in rows:
        k, oid, n = r["event"], r["object_id"], r["sequence"]
        key = (oid, r["variable"])
        ops = []
        if k in MEMORY:
            var = fields.setdefault(key, len(fields) + 1)
            ops = [("r" if k == "READ" else "w") + f"(V{var})"]
        elif k in ("ACQUIRE", "RELEASE"):
            ops = [("acq" if k == "ACQUIRE" else "rel") + f"(L{oid})"]
        elif k in ("FORK", "JOIN"):
            ops = [f'{k.lower()}(T{r["target_thread"]})']
        elif k == "VOLATILE_WRITE":
            released[key].append(f"S{n}")
            ops = [f"fork(S{n})"]
        elif k == "VOLATILE_READ":
            ops = [f"join({s})" for s in released[key]]
        elif regions and k in ("BEGIN", "END"):
            ops = [k.lower()]
        for op in ops:
            output.append(f'T{r["thread_id"]}|{op}|{n}\n')
            mapping.append(n)
    return "".join(output), mapping


def independent(rows: list[Json]) -> tuple[list[list[int]], list[list[int]]]:
    """从原事件求可达性；不依赖 RAPID 向量钟。区域按跨区冲突而非 HB 不可比裁决。"""
    past: dict[int, set[int]] = {}
    last: dict[int, int] = {}
    released: dict[tuple[int, str], list[int]] = defaultdict(list)
    active: dict[int, int] = {}
    region: dict[int, int] = {}
    accesses: dict[tuple[int, str], list[Json]] = defaultdict(list)
    conflicts = []
    edges: dict[tuple[int, int], list[int]] = {}
    for r in rows:
        n, t, k, o = r["sequence"], r["thread_id"], r["event"], r["object_id"]
        key = (o, r["variable"])
        parents = [last[t]] if t in last else []
        if k == "JOIN":
            parents.append(last[r["target_thread"]])
        if k in ("ACQUIRE", "VOLATILE_READ"):
            parents.extend(released[key])
        past[n] = set(parents).union(*(past[p] for p in parents))
        last[t] = n
        if k == "FORK":
            last[r["target_thread"]] = n
        if k in ("RELEASE", "VOLATILE_WRITE"):
            released[key].append(n)
        if k == "BEGIN":
            active[t] = n
        if k == "END":
            active.pop(t)
        if k in MEMORY:
            if t in active:
                region[n] = active[t]
            for a in accesses[key]:
                i = a["sequence"]
                if a["thread_id"] == t or "WRITE" not in {a["event"], k}:
                    continue
                if i not in past[n]:
                    conflicts.append([i, n])
                if i in region and n in region:
                    edges[region[i], region[n]] = [i, n]
            accesses[key].append(r)
    for (left, right), edge in edges.items():
        if (right, left) in edges:
            return conflicts, [edge, edges[right, left]]
    return conflicts, []
