"""E07 只对批准的原字节做整批变换，原目录永远不是输出。"""

import difflib
import json
import tempfile
from collections import defaultdict
from pathlib import Path

from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import digest, publish, put
from concuragent.workspace.copy import materialize

from . import catalog, schedule
from .catalog import Json, encode


def patch(raw: bytes, points: list[Json]) -> tuple[bytes, list[Json]]:
    out = b""
    end = 0
    mapped = []
    for p in sorted(points, key=lambda r: r["start"]):
        lo, hi = p["start"], p["end"]
        if (
            lo < end
            or not 0 <= lo < hi <= len(raw)
            or p["source_sha256"] != digest(raw)
            or digest(raw[lo:hi]) != p["anchor_sha256"]
            or p["action"] not in p["allowed_actions"]
            or p["side"] not in ("before", "after")
            or p["side"] == "after"
            and p["symbol"] != "EXPRESSION_STATEMENT"
        ):
            raise RunError("probe_drift")
        out += raw[end:lo]
        anchor = raw[lo:hi]
        # 将点和动作编入同一常量，验包可区分相同 site 的观察与扰动变体。
        stmt = f'CA_PROBE.hit("{p["site_id"]}:{p["action"]}");'.encode()
        if p["side"] == "before":
            # 同行已有原语句时另起一行，避免 synthetic 同时指向业务代码。
            if out.rpartition(b"\n")[2].strip():
                out += b"\n"
            generated = out.count(b"\n") + 1
            out += stmt + b"\n"
            start = len(out)
            out += anchor
        else:
            start = len(out)
            out += anchor + b"\n"
            generated = out.count(b"\n") + 1
            out += stmt + b"\n"

        def pos(offset: int, out: bytes = out) -> list[int]:
            prefix = out[:offset].decode()
            return [prefix.count("\n") + 1, len(prefix.rsplit("\n", 1)[-1]) + 1]

        mapped.append(
            dict(
                path=p["path"],
                site_id=p["site_id"],
                anchor_sha256=p["anchor_sha256"],
                original=p["range"],
                mapped=pos(start) + pos(start + len(anchor) - 1),
                synthetic=generated,
                action=p["action"],
                status="applied",
            )
        )
        end = hi
    return out + raw[end:], mapped


def apply(folder: Path, sha: str, variant: str, destination: Path) -> Json:
    plan = schedule.load(folder, sha)
    work = folder / "work"
    if (
        destination.exists()
        or destination.is_symlink()
        or destination.resolve().is_relative_to(work.resolve())
    ):
        raise RunError("unsafe_output")
    groups = defaultdict(list)
    if variant != "plain":
        if variant not in plan.variants:
            raise RunError("invalid_variant")
        info = plan.variants[variant]
        points = [json.loads(r) for r in catalog.read(folder, info.name, info.sha).splitlines()]
        _, sites = catalog.analyze(work, plan.snapshot, plan.target == "settlement")
        if schedule.choices(sites, variant) != points:
            raise RunError("probe_drift")
        for p in points:
            groups[p["path"]].append(p)
    maps = []
    changes = []
    diffs: list[str] = []
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        stage = Path(tmp) / "src"
        if materialize(work, stage) != plan.snapshot:
            raise RunError("stale_workspace")
        for path, group in groups.items():
            target = stage / path
            raw = target.read_bytes()
            patched, entries = patch(raw, group)
            maps.extend(entries)
            changes.append(dict(path=path, before=digest(raw), after=digest(patched)))
            diffs.extend(
                difflib.unified_diff(
                    raw.decode().splitlines(True), patched.decode().splitlines(True), path, path
                )
            )
            target.write_bytes(patched)
            helper = target.with_name("CA_PROBE.java")
            pkg = group[0]["owner"].rpartition(".")[0]
            if helper.exists():
                raise RunError("probe_collision")
            helper.write_bytes(
                (f"package {pkg};\n".encode() if pkg else b"")
                + (schedule.ASSETS / "Probe.java").read_bytes()
            )
        if groups:
            parsed = catalog.parse(stage, list(groups))
            for entry in maps:
                if not any(
                    r["kind"] == "site"
                    and r["path"] == entry["path"]
                    and r["range"] == entry["mapped"]
                    and r["anchor_sha256"] == entry["anchor_sha256"]
                    for r in parsed
                ):
                    raise RunError("remap_failed")
        obj = folder / "objects"
        result = dict(
            schema_version=1,
            plan_hash=sha,
            variant=variant,
            files=changes,
            locmap_ref=put(obj, encode(maps)),
            diff_ref=put(obj, "".join(diffs)),
            output=materialize(stage),
        )
        stage.rename(destination)
    return result


def archive(folder: Path, path: Path, result: Json) -> str:
    from concuragent.storage.artifacts import get

    obj = folder / "objects"
    for file, key in (("locmap.json", "locmap_ref"), ("instrumentation.diff", "diff_ref")):
        publish(path / file, get(obj, result[key]).encode())
    raw = encode(result)
    publish(path / "instrumentation.json", raw.encode())
    return put(obj, raw)
