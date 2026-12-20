"""Spring 只归档受限类采集；线程池与外部同步未闭合，不出具 HB 确认。"""

import json
from pathlib import Path

from concuragent.contracts.run import RunError
from concuragent.storage.artifacts import get

from ..study.catalog import Json
from .trace import FILES, require


def review(objects: Path, attempt: str, files: Json) -> Json:
    try:
        data = {key: get(objects, files[key]) for key in FILES}
        meta = json.loads(data[FILES[0]])
        loaded = json.loads(data[FILES[1]])
        locations = json.loads(data[FILES[2]])
        raw = data[FILES[3]]
        require(
            meta["attempt"] == attempt
            and meta["schema_version"] == 1
            and meta["complete"] is True
            and meta["bytes"] == len(raw.encode())
            and meta["max_events"] == 4096
            and meta["pid"] > 0
        )
        require(
            any(
                t["class"] == "cn/bugstack/trigger/http/MarketTradeController"
                and t["loader"] > 0
                and t["before"] != t["after"]
                for t in loaded
            ),
            "class_mismatch",
        )
        events = [json.loads(line) for line in raw.splitlines()]
        require(
            0 < len(events) == meta["events"] <= 4096 and not meta["dropped"] and not meta["gaps"]
        )
        for i, e in enumerate(events, 1):
            require(e["sequence"] == i and str(e["location"]) in locations and e["object_id"] > 0)
        return dict(
            status="collected",
            events=len(events),
            transforms=loaded,
            attempt=attempt,
            reason="external_synchronization_not_closed",
            refs=list(files.values()),
        )
    except (RunError, ValueError, KeyError, TypeError, IndexError, OSError):
        return dict(
            status="incomplete", events=None, attempt=attempt, reason="incomplete_trace", refs=[]
        )
