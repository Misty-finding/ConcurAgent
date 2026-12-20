"""检查引擎的完整终止、映射和独立见证。离线复算仅读取归档。"""

import json
import re
from pathlib import Path

from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import digest, get, put

from ..contracts import Capture
from ..study.catalog import Json, encode
from . import tools, trace
from .trace import require


def alerts(output: str, projected: str) -> list[int]:
    parts = output.splitlines()
    require(len(parts) >= 4 and parts[-4] == "Analysis complete", "invalid_termination")
    indexed = projected.splitlines()
    found = []
    for line in parts[:-4]:
        match = re.fullmatch(r"Race detected at event (\d+) : (.+)", line)
        if not match:
            raise RunError("invalid_output")
        idx = int(match[1])
        require(
            0 < idx <= len(indexed)
            and indexed[idx - 1] == match[2]
            and re.search(r"\|[rw]\(", match[2]),
            "wrong_projection",
        )
        found.append(int(match[2].split("|")[-1]))
    require(
        len(found) == len(set(found))
        and parts[-3] == f"Number of 'racy' events found = {len(found)}"
        and parts[-2] == f"Number of 'racy' lines found = {len(found)}"
        and re.fullmatch(r"Time for analysis = \d+ milliseconds", parts[-1]),
        "invalid_termination",
    )
    return found


def evaluate(
    objects: Path, config: Capture, receipt: Json, source: str, original: str, stage: Path | None
) -> Json:
    case = receipt["case"]
    attempt = receipt["attempt"]
    files = {key: get(objects, ref) for key, ref in receipt["files"].items()}
    try:
        rows = trace.validate(files, attempt, case, source, original)
    except (RunError, KeyError, ValueError, TypeError, IndexError) as e:
        reason = str(e) if isinstance(e, RunError) else "malformed_trace"
        return dict(
            quality="incomplete",
            status="not_run",
            reason=reason,
            verdict="inconclusive",
            candidates=None,
            events=None,
            witness=[],
            cycle=[],
        )
    races, cycle = trace.independent(rows)
    engines: Json = {}
    witness = []
    status = "completed"
    for algorithm in (("HB", "Aerodrome") if case == "region" else ("HB", "SHB")):
        std, mapping = trace.projection(rows, algorithm == "Aerodrome")
        if stage is not None:
            result: Json = {
                "projection_ref": put(objects, std),
                "map_ref": put(objects, encode(mapping)),
            }
            try:
                output = tools.analyze(stage / algorithm, config, attempt, std, algorithm)
                result.update(stdout_ref=put(objects, output), exit_code=0)
            except (RunError, OSError) as exc:
                if str(exc) in ("stale_lease", "cancelled", "deadline"):
                    raise
                result.update(error=str(exc) if isinstance(exc, RunError) else "engine_unavailable")
            receipt["engines"][algorithm] = result
        else:
            result = receipt["engines"][algorithm]
        require(
            get(objects, result["projection_ref"]) == std
            and get(objects, result["map_ref"]) == encode(mapping),
            "wrong_projection",
        )
        try:
            if "error" in result:
                raise RunError(result["error"])
            require(config.engine and result["exit_code"] == 0, "engine_missing")
            output = get(objects, result["stdout_ref"])
            if algorithm == "Aerodrome":
                matched = re.fullmatch(
                    r"Analysis complete\nAtomicity violation detected\nNumber of events analyzed = (\d+)\nTime for full analysis = \d+ milliseconds\n?",
                    output,
                )
                require(matched and 0 < int(matched[1]) <= len(mapping), "invalid_termination")
                engines[algorithm] = dict(status="completed", cycle=cycle)
            else:
                ids = alerts(output, std)
                engines[algorithm] = dict(status="completed", events=ids)
                if algorithm == "HB":
                    witness = next((pair for pair in races if pair[1] in ids), [])
        except RunError as exc:
            if str(exc) in ("missing_artifact", "corrupt_artifact", "bad_reference"):
                raise
            engines[algorithm] = dict(status=str(exc), events=None)
            if algorithm == "HB":
                status = str(exc)
    candidates = engines["HB"]["events"]
    verdict = (
        "inconclusive"
        if candidates is None
        else "confirmed" if witness else "candidate" if candidates or races else "not_reproduced"
    )
    return dict(
        quality="eligible",
        status=status,
        verdict=verdict,
        candidates=candidates,
        events=len(rows),
        witness=[rows[i - 1] for i in witness],
        engines=engines,
        cycle=engines.get("Aerodrome", {}).get("cycle", []),
        cycle_locations=[rows[i - 1] for edge in cycle for i in edge],
    )


def inspect(objects: Path, ref: str, config: Capture, run: str, job: str, contract: str) -> Json:
    batch = json.loads(get(objects, ref))
    require(
        batch["run_id"] == run
        and batch["job_id"] == job
        and batch["contract_hash"] == contract
        and batch["config"] == config.model_dump()
        and batch["schema_version"] == 1,
        "trace_mismatch",
    )
    source = get(objects, config.fixture)
    checks = []
    refs = [ref, config.fixture]
    require([a["case"] for a in batch["trials"]] == list(tools.CASES), "missing_control")
    for trial in batch["trials"]:
        name = trial["case"]
        require(trial["attempt"] == identity(run, job, name), "attempt_mismatch")
        check = evaluate(objects, config, trial, source, batch["class_sha"], None)
        require(check == json.loads(get(objects, trial["review_ref"])), "witness_mismatch")
        checks.append(
            dict(
                case=name,
                attempt=trial["attempt"],
                off_ms=trial["off_ms"],
                on_ms=trial["on_ms"],
                control=trial["control"],
                actual=trial["actual"],
                **check,
            )
        )
        refs.extend([trial["review_ref"], *trial["files"].values()])
        for engine in trial["engines"].values():
            refs.extend(v for k, v in engine.items() if k.endswith("_ref"))
    return dict(cases=checks, source_ref=config.fixture, refs=list(dict.fromkeys(refs)))


def identity(run: str, job: str, case: str) -> str:
    return digest(encode([run, job, case]).encode())[:32]
