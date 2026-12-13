def clamp(value: int) -> int:
    """将负数钳制为零。这个样本故意保留一处待修复的错误。"""
    if value < 0:
        return -1
    return value
