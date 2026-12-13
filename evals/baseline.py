"""复算固定历史记录，独立于产品、模型、旧仓和外部服务。"""

import hashlib
import json
from pathlib import Path

FIXTURE = Path(__file__).parent / "fixtures" / "concurflow-v1.json"
DIGEST = "225865db3697dd0a95bf69692c2902c62dd798f3ccd64f47fdddd4c620d74ed2"


def replay(path: Path = FIXTURE) -> dict[str, object]:
    """从未聚合的输入、输出预留与实耗复算各次准入峰值。"""
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != DIGEST:
        raise ValueError("baseline_changed")
    data = json.loads(raw)
    config = data["configured_entry"]
    control = data["preflight"]
    available = control["available"]
    settled = 0
    peaks: dict[str, int] = {}
    for turn in config["turns"]:
        peaks[turn["stage"]] = settled + turn["input_bound"] + turn["output_bound"]
        settled += turn["input_used"] + turn["output_used"]
    model_time = sum(t["model_s"] for t in config["turns"])
    counter = data["counter"]
    return {
        "version": data["version"],
        "discovery": data["auto_discovery"],
        "preflight_required": sum(control["stage_caps"]),
        "hypothetical_available": available,
        "required_by_stage": peaks,
        "peak": max(peaks.values()),
        "audit_shortfall": max(0, peaks["audit"] - available),
        "actual_tokens": settled,
        "model_seconds": round(model_time, 3),
        "model_share_pct": round(100 * model_time / config["elapsed_s"], 2),
        "counter": {
            key: sum(value == counter["expected"] for value in counter[key])
            for key in ("buggy", "fixed")
        },
        "counter_trials_per_variant": len(counter["seeds"]),
    }


if __name__ == "__main__":
    print(json.dumps(replay(), indent=2))
