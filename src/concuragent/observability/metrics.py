"""仅消费已归档的脱敏运行快照；不导入模型、执行器和数据库。"""

from typing import Any


def summarize(events: list[dict[str, object]], calls: list[dict[str, Any]]) -> dict[str, object]:
    """各节点串行，分别报告模型/工具实测耗时，未知用量不冒充已付费。"""
    elapsed: dict[str, int] = {}
    for row in events:
        node = str(row["node"])
        elapsed[node] = elapsed.get(node, 0) + int(str(row.get("elapsed_ms", 0)))
    peak = used = held = 0
    for call in calls:
        if call["state"] == "released":
            continue
        peak = max(peak, used + held + call["reserved"])
        if call["actual"] is None:
            held += call["reserved"]
        else:
            used += call["actual"]
    return {
        "node_ms": elapsed,
        "model_ms": sum(c["elapsed_ms"] for c in calls),
        "tool_ms": elapsed.get("T04", 0),
        "peak_reservation": peak,
        "charged": used,
        "outstanding": held,
        "tool_executions": sum(e["node"] == "T04" for e in events),
    }
