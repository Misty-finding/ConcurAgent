"""只验证终端命令和报告呈现。回环 RPC 使用固定响应，不启动实验。"""

from textual.widgets import RichLog

from concuragent.transport.rpc import Server
from concuragent.ui.app import ConcurApp


async def test_diagnosis_commands_and_findings(tmp_path):
    starts = []

    async def dispatch(method, params):
        if method == "core.info":
            return {"project": "demo", "model": "offline"}
        if method == "run.start":
            starts.append(params)
            return {"run_id": str(len(starts)), "session": "s"}
        if method == "events.subscribe":
            return {
                "session": "s",
                "events": [],
                "status": "completed",
                "next": "END",
                "budget": {"used": 100, "token_limit": 8000, "held": 0, "unknown": 0},
                "worker_error": None,
                "delta": "",
                "answer": "",
                "error": "",
                "verification": "candidate",
                "review": "",
            }
        assert method == "report.get"
        return {
            "receipts": [],
            "findings": [
                {"claim": "business_concurrency", "verdict": "candidate", "gaps": ["同量对照"]}
            ],
        }

    async with Server(tmp_path, dispatch):
        app = ConcurApp(tmp_path)
        async with app.run_test(size=(110, 35)):
            await app.submit("/counter")
            await app.submit("/business 检查同键重试")
            assert [s["goal"] for s in starts] == ["diagnose", "diagnose"]
            assert starts[0]["counter"] == "docker" and starts[0]["prompt"]
            assert starts[1]["business"] == "original" and starts[1]["prompt"] == "检查同键重试"
            await app.submit("/what")
            text = "".join(x.text for x in app.query_one("#messages", RichLog).lines)
            assert "business_concurrency · candidate" in text and "同量对照" in text
    # 模拟退出后才调度的最后一个计时器回调，此时屏幕与 Core 都已关闭。
    await app.refresh_core()
    assert not app.in_poll
