"""独立复算已结束的 P5 任务；标签留在评分端，缺席、无效、未决不算阴性。"""

import argparse
import asyncio
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from concuragent.reports.experiment import report
from concuragent.reports.session import query
from concuragent.storage.artifacts import get

TRUTH: dict[str, dict[str, bool | None]] = {
    "jvm_data_race": {
        "plain": True,
        "monitor": False,
        "distinct": False,
        "publication": False,
        "region": False,
        "limited": None,
        "gap": None,
    },
    "atomicity_violation": {"region": True},
    "business_concurrency": {"injected": True, "dirty": None},
}


def counts(expected: dict[str, bool | None], actual: dict[str, str]) -> dict[str, int]:
    out = dict(TP=0, FP=0, FN=0, TN=0, invalid=0, unresolved=0, missing=0, total=len(expected))
    for case, label in expected.items():
        status = actual.get(case)
        if status is None:
            out["missing"] += 1
        elif status == "confirmed":
            out["TP" if label else "FP"] += 1
        elif label is None:
            out["invalid"] += 1
        elif status in ("refuted", "not_reproduced"):
            out["FN" if label else "TN"] += 1
        else:
            out["unresolved"] += 1
    return out


async def score(home: Path, keys: list[str]) -> dict[str, Any]:
    observed: dict[str, dict[str, str]] = {c: {} for c in TRUTH}
    runs = []
    for key in keys:
        data = await report(home, key)
        events = (await query(home, key, "trace"))["timeline"]
        start = datetime.fromisoformat(events[0]["at"])

        elapsed: dict[str, int] = {}
        for e in events:
            if e["actor"] == "worker":
                elapsed.setdefault(
                    e["node"],
                    round((datetime.fromisoformat(e["at"]) - start).total_seconds() * 1000),
                )

        idx = data["evidence_index"]
        refs = set(idx["input_refs"])
        for ref in refs:
            get(home / "runs" / key / "objects", ref)
        for job in data["experiments"]:
            row = dict(
                run_id=key,
                variant=idx["variant"],
                status=data["recomputed"],
                raw=job["result_ref"],
                first_e12_ms=elapsed.get("E12") if job["trials"] else None,
                e14_ms=elapsed.get("E14"),
                verified_refs=len(refs),
                paid_requests=data["real_requests"],
                tokens=data["budget"]["used"],
            )
            if "jvm" in job:
                for case in job["jvm"]["cases"]:
                    observed["jvm_data_race"][case["case"]] = case["verdict"]
                observed["atomicity_violation"]["region"] = data["findings"][2]["verdict"]
                row["jvm_ms"] = {c["case"]: [c["off_ms"], c["on_ms"]] for c in job["jvm"]["cases"]}
            if "pairs" in job:
                row.update(
                    target=job["scenario"]["target"],
                    planned=job["scenario"]["slots"],
                    collected=len(job["trials"]),
                    valid_pairs=sum(p["overlap"] for p in job["pairs"]),
                    reproduced=sum(
                        p["overlap"] and p["verdict"] == "violated" for p in job["pairs"]
                    ),
                    reason=job["reason"],
                    cleanup=job["cleanup"],
                )
                if idx["variant"] in TRUTH["business_concurrency"]:
                    observed["business_concurrency"][idx["variant"]] = data["recomputed"]
            runs.append(row)
    return dict(
        schema_version=1,
        controls={k: counts(v, observed[k]) for k, v in TRUTH.items()},
        runs=runs,
        holdout="not_provided",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state", type=Path)
    parser.add_argument("runs", nargs="+")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(score(args.state.resolve(), args.runs)), indent=2))
