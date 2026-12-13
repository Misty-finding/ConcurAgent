"""固定动作序列；不访问外部模型或配置。"""

from dataclasses import dataclass

from concuragent.contracts.run import RunError
from concuragent.contracts.tools import ReadRequest, ToolResult


@dataclass(frozen=True, slots=True)
class Quote:
    """引用一个已经实际读取的文件片段。"""

    source: ToolResult


class ScriptedProvider:
    """每个 Run 独享一个只读脚本。"""

    def __init__(self, script: tuple[str, ...] = ("read", "quote")) -> None:
        self._steps = iter(script)

    def respond(self, request: ReadRequest, observation: ToolResult | None) -> ReadRequest | Quote:
        """第一次请求读取，第二次仅引用回填的内容。"""
        action = next(self._steps, None)
        match action:
            case "read":
                return request
            case "quote":
                if observation is None:
                    raise RunError("missing_evidence")
                return Quote(observation)
            case None:
                raise RunError("script_exhausted")
            case _:
                raise RunError("unsupported_action")
