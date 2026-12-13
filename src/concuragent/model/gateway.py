"""本阶段唯一允许的调用通道是本地脚本。"""

from concuragent.contracts.run import RunError, RunState
from concuragent.contracts.tools import ReadRequest
from concuragent.model.scripted import Quote, ScriptedProvider


class ModelGateway:
    """一个实例对应一次只读任务；没有联网或自动重试路径。"""

    def __init__(self, provider: ScriptedProvider) -> None:
        self._provider = provider
        self._turns = 0

    async def request(self, state: RunState) -> ReadRequest | Quote:
        """限定脚本为一次读取和一次引用。"""
        if self._turns >= 2:
            raise RunError("turn_limit")
        self._turns += 1
        return self._provider.respond(state.request, state.evidence)
