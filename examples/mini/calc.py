def non_negative(value: int) -> int:
    """负数返回零，其他输入原样返回。"""
    if value < 0:
        return 0
    return value
