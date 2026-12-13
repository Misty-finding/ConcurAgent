"""从同一份运行结果生成终端或机器可读报告。"""

import json
from dataclasses import asdict

from concuragent.contracts.run import RunResult

_MESSAGES = {
    "path_denied": "请指定工作区内的相对路径，不支持隐藏目录、链接或目录穿越。",
    "unsupported_type": "仅支持 .py、.java、.md、.txt 文件。",
    "file_too_large": "文件超过 256 KiB 读取上限。",
    "invalid_range": "行范围无效：请使用文件内的行号，一次最多读取 80 行。",
    "unreadable_file": "找不到文件或当前用户没有读取权限。",
    "invalid_text": "需要 UTF-8 编码且不含异常控制字符的文本。",
}


def render(result: RunResult, *, as_json: bool) -> str:
    """输出实际观测的原文和引用，不额外请求模型。"""
    if as_json:
        return json.dumps({"mode": "scripted", **asdict(result)}, ensure_ascii=False)
    if result.status == "failed":
        code = result.error or "unknown"
        return f"读取失败 [{code}]：{_MESSAGES.get(code, '离线任务未完成。')}"
    source = result.evidence
    if source is None:
        raise ValueError("成功的读取必须携带证据")
    numbered = (
        f"{number:4} | {line}" for number, line in enumerate(source.text.split("\n"), source.start)
    )
    return "\n".join(
        [
            f"{source.path}:{source.start}-{source.end}（共 {source.total_lines} 行，离线引用）",
            *numbered,
            f"SHA-256: {source.sha256}",
        ]
    )
