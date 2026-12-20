"""用 JDK 解析原始源码。行列按 Unicode 码点计，字节偏移为半开区间。"""

import json
import re
from pathlib import Path
from typing import Any

from concuragent.contracts.plan import Study
from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import digest, get, publish, put
from concuragent.workspace.copy import materialize

from ..backend import command, jdk
from ..business import project, source

Json = dict[str, Any]
SCANNER = Path(__file__).with_name("Scan.java")
SETTLE = project.SETTLE


def encode(obj: object) -> str:
    return json.dumps(
        obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def lines(rows: list[Json]) -> str:
    return "".join(encode(r) + "\n" for r in rows)


def owned(folder: Path, name: str) -> Path:
    if not re.fullmatch(r"(?:variants/[a-z_]+/)?[a-z-]+\.jsonl?", name):
        raise RunError("invalid_study_name")
    path = folder / "study" / name
    if (
        path.resolve() != path.absolute()
        or (folder / "objects").resolve() != (folder / "objects").absolute()
    ):
        raise RunError("invalid_study_file")
    return path


def freeze(folder: Path, name: str, text: str) -> str:
    if (
        len(text.encode()) > 4 * 1024**2
        or name.endswith(".jsonl")
        and any(len(row.encode()) > 131072 for row in text.splitlines())
    ):
        raise RunError("study_size")
    owned(folder, name)
    ref = put(folder / "objects", text)
    publish(folder / "study" / name, text.encode())
    return ref


def read(folder: Path, name: str, ref: str) -> str:
    path = owned(folder, name)
    if (
        not path.is_file()
        or path.is_symlink()
        or path.resolve() != path.absolute()
        or path.stat().st_size > 4 * 1024**2
    ):
        raise RunError("invalid_study_file")
    raw = get(folder / "objects", ref)
    if path.read_bytes() != raw.encode():
        raise RunError("study_drift")
    return raw


def parse(work: Path, paths: list[str]) -> list[Json]:
    raw = command(
        [
            jdk("java"),
            "-Xmx256m",
            "-Dfile.encoding=UTF-8",
            str(SCANNER),
            str(work.resolve()).removeprefix("\\\\?\\"),
            *paths,
        ],
        SCANNER.parent,
        45,
    )
    rows: list[Json] = []
    for name in paths:
        data = (work / name).read_bytes()
        text = data.decode()
        offsets = {0: 0}
        units = 0
        for i, ch in enumerate(text):
            units += 2 if ord(ch) > 65535 else 1
            offsets[units] = i + 1
        for line in raw.decode().splitlines():
            path, owner, method, kind, symbol, start, end, depth = line.split("\t")
            if path != name:
                continue
            lo, hi = offsets[int(start)], offsets[int(end)]

            def pos(i: int, text: str = text) -> list[int]:
                return [text.count("\n", 0, i) + 1, i - text.rfind("\n", 0, i)]

            rows.append(
                dict(
                    module=name.partition("/")[0],
                    path=name,
                    owner=owner,
                    method=method,
                    kind=kind,
                    symbol=symbol,
                    range=pos(lo) + pos(hi - 1),
                    start=len(text[:lo].encode()),
                    end=len(text[:hi].encode()),
                    source_sha256=digest(data),
                    anchor_sha256=digest(text[lo:hi].encode()),
                    loop=int(depth) > 0,
                )
            )
    return rows


def analyze(work: Path, snapshot: str, settlement: bool = False) -> tuple[Json, list[Json]]:
    if materialize(work) != snapshot:
        raise RunError("stale_workspace")
    target = "settlementMarketPayOrder" if settlement else "lockMarketPayOrder"
    service = SETTLE if settlement else source.LOCK
    paths = [source.ENTRY, service, source.REPO]
    rows = parse(work, paths)
    methods = [r for r in rows if r["kind"] == "method"]
    for path in paths:
        if (
            len([r for r in methods if r["path"] == path and r["method"].startswith(target + "(")])
            != 1
        ):
            raise RunError("ambiguous_entry")
    facts: list[Json] = []
    sites: list[Json] = []
    for r in rows:
        name = r["method"].split("(")[0]
        if r["kind"] != "field" and name not in (
            target,
            "lockOutTradeNo",
            "unlockOutTradeNo",
            "queryMarketPayOrderEntityByOutTradeNo",
        ):
            continue
        if r["kind"] != "site":
            facts.append(r)
            continue
        if name != target or r["path"] == source.REPO:
            continue
        calls = [
            c["symbol"]
            for c in rows
            if c["path"] == r["path"]
            and c["kind"] == "call"
            and r["start"] <= c["start"] < r["end"]
        ]
        key = (
            "entry"
            if r["path"] == source.ENTRY and r["symbol"] == "IF"
            else (
                "lock"
                if r["path"] == service
                and "lockOutTradeNo" in calls
                and r["symbol"] == "EXPRESSION_STATEMENT"
                else "context"
            )
        )
        if key == "entry" and any(s["purpose"] == "entry" for s in sites):
            key = "context"
        for side in (["before", "after"] if r["symbol"] == "EXPRESSION_STATEMENT" else ["before"]):
            site = digest(encode([snapshot, r, side]).encode())
            sites.append(
                dict(
                    **r,
                    site_id=site,
                    side=side,
                    purpose=key,
                    risk_refs=calls or [target],
                    allowed_actions=(
                        ["MARK", "MARK_CCT"] if key != "context" and side == "before" else ["MARK"]
                    ),
                    hotness="hot" if r["loop"] else "warm",
                    hotness_basis="loop" if r["loop"] else "request",
                    priority="high" if key != "context" else "low",
                    priority_basis=key,
                )
            )
    sites.sort(key=lambda s: (s["path"], s["start"], s["side"], s["site_id"]))
    sql = "updateAddCompleteCount" if settlement else "updateAddLockCount"
    mapper = source.mapper((work / source.XML).read_text("utf8"), sql)
    if mapper.dynamic:
        raise RunError("dynamic_mapper")
    edges = []
    missing = []
    for origin, dest, callee in [
        (paths[0], service, target),
        (service, source.REPO, target),
        (source.REPO, source.XML, sql),
    ]:
        calls = [
            r["range"]
            for r in facts
            if r["path"] == origin
            and r["kind"] == "call"
            and r["symbol"] == callee
            and r["method"].startswith(target + "(")
        ]
        if not calls:
            missing.append(f"{origin} -> {callee} 未解析")
            continue
        edges.append(
            {
                "path": origin,
                "to": callee,
                "destination": dest,
                "ranges": calls,
                "resolution": "syntax",
            }
        )
    structure = dict(
        edges=edges,
        schema_version=1,
        snapshot=snapshot,
        parser=digest(SCANNER.read_bytes()),
        entry=target,
        threads=["HTTP worker"],
        business_key=["userId", "outTradeNo"],
        facts=facts,
        resources=[
            "group_buy_order.lock_count",
            "group_buy_order_list.status",
            "group_buy_order.complete_count",
        ],
        mapper=dict(path=source.XML, **mapper.model_dump()),
        hypothesis=(
            "同一待结算订单重复回调是否多次累计完成人数"
            if settlement
            else "同键重试可能越过检查，重复更新团队计数"
        ),
        counter_evidence=["按订单加锁和状态条件更新可能排除重复写入"],
        gaps=[*missing, "静态调用仅按语法识别，代理、异步调度和事务实际生效范围待运行证据"],
        site_count=len(sites),
    )
    return structure, sites


def index(folder: Path, run: str, snapshot: str, settlement: bool = False) -> Json:
    structure, sites = analyze(folder / "work", snapshot, settlement)
    structure["run_id"] = run
    refs = {}
    for name, body in [
        ("concurrency-structure.json", encode(structure)),
        ("probe-catalog.jsonl", lines(sites)),
    ]:
        refs[name] = freeze(folder, name, body)
    return dict(schema_version=1, run_id=run, snapshot=snapshot, refs=refs, sites=len(sites))


def lookup(folder: Path, run: str, manifest: Json, term: str, start: int = 1) -> Json:
    if manifest["run_id"] != run or not 1 <= start <= 10000 or len(term) > 128:
        raise RunError("invalid_query")
    refs = manifest["refs"]
    doc = json.loads(read(folder, "concurrency-structure.json", refs["concurrency-structure.json"]))
    catalog = read(folder, "probe-catalog.jsonl", refs["probe-catalog.jsonl"])
    if (
        doc["run_id"] != run
        or doc["snapshot"] != manifest["snapshot"]
        or doc["site_count"] != manifest["sites"]
    ):
        raise RunError("invalid_manifest")
    sites = [json.loads(line) for line in catalog.splitlines()]
    if (
        manifest["schema_version"] != 1
        or doc["schema_version"] != 1
        or len(sites) != manifest["sites"]
        or lines(sites) != catalog
    ):
        raise RunError("invalid_manifest")
    rows = [*doc.pop("facts"), *sites]
    matches = [r for r in rows if term.casefold() in encode(r).casefold()]
    return dict(
        structure=doc, rows=matches[start - 1 : start + 19], total=len(matches), start=start
    )


def query(folder: Path, ref: str, snapshot: str, action: Study) -> str:
    manifest = json.loads(get(folder / "objects", ref))
    if manifest["snapshot"] != snapshot:
        raise RunError("study_drift")
    doc = lookup(folder, folder.name, manifest, "site_id")["structure"]
    if action.view == "sites":
        rows = [
            json.loads(r)
            for r in get(folder / "objects", manifest["refs"]["probe-catalog.jsonl"]).splitlines()
        ]
    elif action.view in {"mapper", "hypothesis", "memory"}:
        keys = {
            "mapper": ["mapper", "resources"],
            "hypothesis": ["hypothesis", "counter_evidence", "gaps"],
            "memory": ["entry", "edges", "resources", "gaps", "parser"],
        }[action.view]
        rows = [{k: doc[k] for k in keys}]
    else:
        rows = json.loads(get(folder / "objects", manifest["refs"]["concurrency-structure.json"]))[
            "facts"
        ]
        if action.view == "synchronization":
            rows = [
                r
                for r in rows
                if re.search("lock|monitor|synchronized|transactional", r["symbol"], re.I)
            ]
    hits = [r for r in rows if action.term.casefold() in encode(r).casefold()]
    return encode(
        dict(
            source_ref=ref,
            snapshot=snapshot,
            start=action.start,
            total=len(hits),
            rows=hits[action.start - 1 : action.start + 4],
        )
    )
