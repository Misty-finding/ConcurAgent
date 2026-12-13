"""只读工具的输入、上限和带来源的输出。"""

from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    suffixes: frozenset[str]
    max_bytes: int
    max_lines: int


READ = ToolSpec("read", frozenset({".py", ".java", ".md", ".txt"}), 256 * 1024, 80)


class ReadRequest(BaseModel):
    """相对路径和从 1 开始、两端包含的行范围。"""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    path: str
    start: int = 1
    end: int | None = None


class ReadError(Exception):
    """对外仅暴露稳定的失败代码，不回显文件正文。"""


@dataclass(frozen=True, slots=True)
class ToolResult:
    path: str
    start: int
    end: int
    total_lines: int
    text: str
    sha256: str
