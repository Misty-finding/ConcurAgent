"""首条只读路径。仅注册已实现的节点，后续再接持久化与作业。"""

from concuragent.contracts.run import RunState

ALLOWED = {
    "R01": {"R06"},  # 创建 → 固定响应
    "R06": {"R08"},  # 接收 → 解析
    "R08": {"T02", "R10"},  # 授权读取或核对引用
    "T02": {"T04"},
    "T04": {"R09"},
    "R09": {"R06"},  # 回填后才能获取下一条响应
    "R10": {"R11"},
    "R11": set(),
}


def advance(state: RunState, target: str, *, failed: bool = False) -> None:
    """拒绝跳过授权、回填和验证；失败可以从任一活动节点封存。"""
    current = state.trace[-1] if state.trace else None
    if current is None:
        allowed = target == "R01"
    elif failed:
        allowed = current != "R11" and target == "R11"
    else:
        allowed = target in ALLOWED[current]
    if not allowed:
        raise RuntimeError(f"非法状态转移: {current} -> {target}")
    state.trace.append(target)
