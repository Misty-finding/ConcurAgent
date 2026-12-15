"""终端客户端只持有 RPC 客户端与展示游标，不直接操作数据库。"""

import json
from pathlib import Path
from uuid import uuid4

from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Footer, Input, RichLog, Static

from concuragent.contracts.run import RunError
from concuragent.transport.rpc import Client


class ConcurApp(App[None]):
    TITLE = "ConcurAgent"
    CSS = """
    Screen { background: #101924; color: #e9edf2; }
    #project { height: 3; padding: 1 2; background: #182c3b; color: #80e4d1; }
    #content { height: 1fr; }
    #left { width: 2fr; }
    #activity { width: 1fr; border-left: solid #324659; }
    #budget { height: 5; padding: 1; color: #e6c98d; }
    #messages, #trace { height: 1fr; padding: 0 1; }
    #delta { height: auto; max-height: 5; padding: 0 1; color: #95c4de; }
    #command { margin: 0 1; }
    #hint { height: 1; margin: 0 2; color: #88a5be; }
    """
    BINDINGS = [
        ("ctrl+q", "quit", "退出"),
        ("f2", "sessions", "会话"),
        ("f6", "evidence", "证据"),
        ("ctrl+x", "cancel", "取消任务"),
    ]

    def __init__(self, home: Path, run_id: str = "") -> None:
        super().__init__()
        self.client = Client(home)
        self.key = run_id
        self.session = ""
        self.seq = 0
        self.ticket = ""
        self.last = ""
        self.in_poll = False

    def compose(self) -> ComposeResult:
        yield Static("ConcurAgent  /  连接本地 Core…", id="project", markup=False)
        with Horizontal(id="content"):
            with Vertical(id="left"):
                yield RichLog(id="messages", wrap=True, markup=False, max_lines=500)
                yield Static("", id="delta", markup=False)
            with Vertical(id="activity"):
                yield Static("等待任务", id="budget", markup=False)
                yield RichLog(id="trace", wrap=True, markup=False, max_lines=300)
        yield Static(
            "/counter /business /approve /deny /what /evidence /new /open /resume /repair",
            id="hint",
        )
        yield Input(placeholder="输入代码问题，按 Enter 发送", id="command")
        yield Footer()

    def say(self, text: str) -> None:
        self.query_one("#messages", RichLog).write(text)

    async def on_mount(self) -> None:
        self.query_one(Input).focus()
        await self.refresh_core()
        self.set_interval(0.6, self.refresh_core)

    async def refresh_core(self) -> None:
        # 退出时 Textual 会先卸载屏幕，再停计时器。晚到的回调不能访问已卸载组件。
        if self.in_poll or not self.is_running:
            return
        self.in_poll = True
        title = self.query_one("#project", Static)
        try:
            info = await self.client.call("core.info")
            if not self.is_running:
                return
            title.update(
                f"ConcurAgent   /   {info['project']}   ·   {info['model']}   ·   {self.key or '新会话'}"
            )
            if self.key and self.last not in {"completed", "cancelled", "failed", "partial"}:
                await self.poll_run(self.key)
        except (RunError, OSError, ValueError) as exc:
            title.update(f"Core 暂不可用，正在重连 · {exc}")
        finally:
            self.in_poll = False

    async def poll_run(self, key: str) -> None:
        data = await self.client.call("events.subscribe", run_id=key, after_seq=self.seq)
        if not self.is_running or key != self.key:
            return
        self.session = data["session"]
        for event in data["events"]:
            self.query_one("#trace", RichLog).write(
                f"{event['seq']:03}  {event['node']}   {event['detail']}"
            )
            self.seq = event["seq"]
        budget = data["budget"]
        stage = data["jobs"][-1]["stage"] if data.get("waiting") == "job" else None
        self.query_one("#budget", Static).update(
            f"{data['status']} · {stage or data['next']}\n用量 {budget['used']} / {budget['token_limit']}\n"
            f"在途 {budget['held']}   未知 {budget['unknown']}"
        )
        self.query_one("#delta", Static).update(data["worker_error"] or data["delta"])

        pending = data.get("approval", {}).get("action_hash", "")
        if data["status"] != self.last or pending and self.ticket != pending:
            self.last = data["status"]
            if self.last == "waiting" and data.get("waiting") == "job":
                self.ticket = ""
                self.say("实验执行中 · " + data["jobs"][-1]["id"])
            elif self.last == "waiting":
                ticket = data["approval"]
                self.ticket = ticket["action_hash"]
                self.say(
                    "等待审批 · 仅在信任副本代码时批准\n"
                    + json.dumps(ticket["action"], ensure_ascii=False)
                )
            elif self.last != "running":
                self.ticket = ""
                if data["answer"]:
                    self.say(data["answer"])
                if data["error"]:
                    self.say(f"{self.last}: {data['error']}")
                self.say("验证: " + data["verification"] + "  " + data["review"])

    def select_run(self, key: str) -> None:
        self.key = key
        self.seq = 0
        self.last = self.ticket = ""
        self.query_one("#trace", RichLog).clear()

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        event.input.clear()
        if not text:
            return
        try:
            await self.submit(text)
        except (RunError, OSError, ValueError) as exc:
            self.say(f"未执行：{exc}")

    async def submit(self, text: str) -> None:
        command, _, arg = text.partition(" ")
        call = self.client.call
        if command == "/new":
            self.session = (await call("session.open"))["session"]
            self.select_run("")
            self.query_one("#messages", RichLog).clear()
            self.query_one("#budget", Static).update("等待任务")
            self.query_one("#delta", Static).update("")
        elif command == "/open":
            result = await call("run.status", run_id=arg)
            self.select_run(arg)
            self.session = result["session"]
        elif command in {"/approve", "/deny"}:
            if not self.ticket:
                raise RunError("no_approval")
            await call(
                "approval.resolve",
                run_id=self.key,
                action_hash=self.ticket,
                decision="allow" if command == "/approve" else "deny",
            )
            self.ticket = self.last = ""
        elif command == "/resume":
            await call("run.resume", run_id=self.key)
            self.last = ""
        elif command == "/evidence":
            ref, _, start = arg.partition(" ")
            self.say(
                (await call("artifact.read", run_id=self.key, ref=ref, start=int(start or "1")))[
                    "text"
                ]
            )

        elif command == "/sessions":
            for item in (await call("session.resume"))["runs"]:
                self.say(f"{item['run_id']}  {item['status']}  {item['prompt']}")
        elif command == "/cancel":
            await call("run.cancel", run_id=self.key)
            self.last = ""
        elif command == "/what":
            report = await call("report.get", run_id=self.key)
            for finding in report.get("findings", []):
                self.say(f"{finding['claim']} · {finding['verdict']}")
                if finding["gaps"]:
                    self.say("待核实 · " + "、".join(finding["gaps"]))
            for r in report["receipts"]:
                self.say(f"#{r['turn']} {r['tool']} · {r['preview']}")
        elif command.startswith("/") and command not in {"/repair", "/counter", "/business"}:
            raise RunError("unknown_command")
        else:
            self.say("你  ›  " + text)
            goal = "inspect"
            prompt = text
            if command in {"/counter", "/business"}:
                goal = "diagnose"
                prompt = arg or (
                    "诊断计数器丢失更新" if command == "/counter" else "诊断拼团锁单重复占位"
                )
            elif command == "/repair":
                goal = "repair"
                prompt = arg
            task = await call(
                "run.start",
                prompt=prompt,
                business="original" if command == "/business" else None,
                counter="docker" if command == "/counter" else None,
                goal=goal,
                client_key=uuid4().hex,
                session=self.session,
            )
            self.select_run(task["run_id"])
            self.session = task["session"]
        await self.refresh_core()

    async def _shortcut(self, text: str) -> None:
        try:
            await self.submit(text)
        except (RunError, OSError, ValueError) as exc:
            self.say(str(exc))

    async def action_sessions(self) -> None:
        await self._shortcut("/sessions")

    async def action_evidence(self) -> None:
        await self._shortcut("/what")

    async def action_cancel(self) -> None:
        await self._shortcut("/cancel")
