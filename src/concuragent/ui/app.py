"""终端客户端只持有 RPC 客户端与展示游标，不直接操作数据库。"""

import json
from pathlib import Path
from uuid import uuid4

from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, Footer, Input, RichLog, Static

from concuragent.contracts.run import RunError
from concuragent.transport.rpc import Client

from .input_intent import parse_intent
from .project_screen import ProjectConfirm, ProjectScreen


class ConcurApp(App[None]):
    TITLE = "ConcurAgent"
    CSS = """
    Screen { background: #101924; color: #e9edf2; }
    #project { height: 3; padding: 1 2; background: #182c3b; color: #80e4d1; }
    .workbench-nav { height: 3; }
    .workbench-nav Button { margin: 0 1; }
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
        ("f3", "project", "打开项目"),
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
        self.view_generation = 0
        self.info: dict[str, object] = {}

    def compose(self) -> ComposeResult:
        yield Static("ConcurAgent  /  连接本地 Core…", id="project", markup=False)
        with Horizontal(classes="workbench-nav"):
            yield Button("打开本地项目", id="nav-project")
            yield Button("登记样例", id="nav-intake")
            yield Button("演示问答 / 会话", id="nav-chat")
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
        if self.in_poll or not self._chat_visible():
            return
        self.in_poll = True
        title = self.query_one("#project", Static)
        generation = self.view_generation
        try:
            info = await self.client.call("core.info")
            if not self._chat_visible() or generation != self.view_generation:
                return
            self.info = info
            title.update(
                f"ConcurAgent / {'演示问答' if info.get('mode') == 'demo' else '会话问答'}"
                f" · {info.get('chat_root', info['project'])} · {info['model']} · {self.key or '新会话'}"
            )
            if self.key and self.last not in {"completed", "cancelled", "failed", "partial"}:
                await self.poll_run(self.key)
        except (RunError, OSError, ValueError) as exc:
            if self._chat_visible():
                title.update(f"Core 暂不可用，正在重连 · {exc}")
        finally:
            self.in_poll = False

    async def poll_run(self, key: str) -> None:
        generation = self.view_generation
        data = await self.client.call("events.subscribe", run_id=key, after_seq=self.seq)
        if not self._chat_visible() or key != self.key or generation != self.view_generation:
            return
        self.session = data["session"]
        for event in data["events"]:
            self.query_one("#trace", RichLog).write(
                f"{event['seq']:03}  {event['node']}   {event['detail']}"
            )
            self.seq = event["seq"]
        budget = data["budget"]
        stage = data["jobs"][-1]["stage"] if data.get("waiting") == "job" else None
        demo_chat = self.info.get("mode") == "demo" and data.get("goal", "inspect") == "inspect"
        status = (
            "演示结束 · 未做并发诊断"
            if demo_chat and data["status"] == "completed"
            else (f"运行状态：{data['status']} · {stage or data['next']}")
        )
        self.query_one("#budget", Static).update(
            f"{status}\n用量 {budget['used']} / {budget['token_limit']}\n"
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
                if demo_chat and self.last == "completed":
                    self.say("演示结束，未做并发诊断。")
                else:
                    self.say("验证: " + data["verification"] + "  " + data["review"])

    def select_run(self, key: str) -> None:
        self.view_generation += 1
        self.key = key
        self.seq = 0
        self.last = self.ticket = ""
        self.query_one("#trace", RichLog).clear()
        self.query_one("#delta", Static).update("")
        self.query_one("#budget", Static).update("等待任务")

    def _chat_visible(self) -> bool:
        return self.is_running and self.screen is self.screen_stack[0]

    def _detach_chat(self) -> None:
        if self._chat_visible():
            self.select_run(self.key)

    def _pick_project(self, path: str = "", ambiguous: bool = False) -> None:
        self._detach_chat()
        self.push_screen(ProjectConfirm(path, ambiguous), self._project_selected)

    def _project_selected(self, path: str | None) -> None:
        if path:
            self.push_screen(ProjectScreen(path, self.action_intake))

    def action_project(self) -> None:
        if self._chat_visible():
            self._pick_project()

    def action_intake(self) -> None:
        from .intake_screen import IntakeScreen

        self._detach_chat()
        self.push_screen(IntakeScreen(self.client))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if not self._chat_visible():
            return
        if event.button.id == "nav-project":
            self.action_project()
        elif event.button.id == "nav-intake":
            self.action_intake()
        elif event.button.id == "nav-chat":
            self.query_one("#command", Input).focus()

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        if not self._chat_visible() or event.input.id != "command":
            return
        text = event.value.strip()
        event.input.clear()
        if not text:
            return
        try:
            await self.submit(text)
        except (RunError, OSError, ValueError) as exc:
            self.say(f"未执行：{exc}")

    async def submit(self, text: str) -> None:
        if not self._chat_visible():
            return
        intent = parse_intent(text)
        if intent.kind in {"project", "ambiguous"}:
            self._pick_project(intent.value, intent.kind == "ambiguous")
            return
        if intent.value == "/intake":
            self.action_intake()
            return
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
        if self._chat_visible():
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
