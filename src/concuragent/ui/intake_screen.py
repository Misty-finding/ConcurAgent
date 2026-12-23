"""Registered sample workbench. All durable actions go through the local Core."""

from time import time
from uuid import uuid4

from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.screen import Screen
from textual.widgets import Button, Input, Select, Static

from concuragent.contracts.run import RunError
from concuragent.transport.rpc import Client, Data

STATES = {
    "waiting": "待审批",
    "approved": "已批准，等待推进",
    "denied": "已拒绝",
    "expired": "审批过期",
    "effective": "有效完成",
    "reconcile": "待对账",
    "blocked": "阻断",
    "not_started": "未启动",
    "invalid": "证据无效",
    "not_covered": "目标未覆盖",
    "unresolved": "未决",
}
ACTIONS = ("intake-allow", "intake-deny", "intake-advance", "intake-cancel", "intake-evidence")


def describe(view: Data) -> str:
    item = view["item"]
    content = [
        f"{'计划预览 · 不执行' if view['preview'] else '登记样例送测'} · {view['batch_id']}",
        f"{view['sample_root']}  /  {item['module']}  /  快照 {item['snapshot']}",
        f"目标：{item['target']} · {item['field']}",
        f"批次有效 {view['effective']}/{view['total']} · {view['counts']}"
        + (" · 推进中" if view["active"] else ""),
        f"当前项：{item['item_id']} · {STATES.get(item['state'], item['state'])} · {item['reason']}",
        f"总预算：{item['limits']['tokens']} Token / {item['limits']['turns']} 轮 / {item['limits']['seconds']} 秒",
    ]
    if view["error"]:
        content.append("推进未完成：" + view["error"])
    for slot in item["rounds"]:
        content += [
            "",
            f"第 {slot['round']} 轮 · Run 状态 {slot['status']} · {slot.get('stage') or '—'}",
            f"Run：{slot['run_id'] or '未启动'} · 计划：{slot['plan_ref'] or '未冻结'}",
        ]
        if prev := slot["prior_ref"]:
            content.append(f"补测依据：首轮原件 {prev}；本轮需独立审批")
        if slot["dependency_error"]:
            content.append("首轮原件待对账：" + slot["dependency_error"])
        if approval := slot.get("approval"):
            plan = approval["intake"]
            proposal = plan["proposal"]
            content.append(
                f"入口 {proposal['entry_id']} · {proposal['field']} · {proposal['reason']}"
            )
            content.append(
                "引用：" + "、".join(f"{c['start']}–{c['end']}" for c in proposal["citations"])
            )
            content.append("工具链：" + plan["toolchain_ref"])
        if job := slot.get("evidence"):
            coverage = (job["coverage"] or {}).get("status", "未核实")
            content += [
                f"入口 {job['entry_id']} · 覆盖 {coverage} · 结论 {job['verdict']} · {job['reason']}",
                f"清理 {'已核实' if job['cleanup'] else '待对账'} · 原件 {job['result_ref']}",
            ]
            for entry in job.get("witness") or []:
                content.append(f"  {entry['method']}:{entry['line']} · {entry['event']}")
        else:
            content.append("覆盖、结论和清理：尚无已签收证据")
    return "\n".join(content)


class IntakeScreen(Screen[None]):
    CSS = """
    IntakeScreen Horizontal { height: auto; }
    IntakeScreen Button { min-width: 10; margin: 0 1; }
    IntakeScreen Select { width: 27; }
    IntakeScreen Input { width: 1fr; }
    #intake-title, #intake-status { padding: 0 1; }
    #intake-detail { padding: 1; }
    """
    BINDINGS = [("escape", "back", "返回")]

    def __init__(self, client: Client) -> None:
        super().__init__(id="intake-workbench")
        self.client = client
        self.batch_key = self.item = ""
        self.generation = 0
        self.busy = False
        self.view: Data | None = None
        self.requests: dict[tuple[str, str, str, str], str] = {}
        self.page = 1

    def compose(self) -> ComposeResult:
        yield Static("登记样例工作台 · 与当前打开的外部项目分开", id="intake-title", markup=False)
        with Horizontal():
            yield Select[str]([], prompt="选择登记模块", id="intake-module", disabled=True)
            yield Select([("固定脚本", "script")], value="script", id="intake-group", disabled=True)
            yield Input(
                value="检查同一实例的目标字段是否被多线程访问", id="intake-target", max_length=800
            )
            yield Button("预览", id="intake-preview", disabled=True)
            yield Button("创建实跑批次", id="intake-submit", disabled=True)
        with Horizontal():
            yield Input(
                placeholder="批次 ID（可重连或打开 CLI 批次）", id="intake-key", max_length=48
            )
            yield Button("打开批次", id="intake-open")
            yield Button("列出批次", id="intake-list")
            yield Select[str]([], prompt="选择送测项", id="intake-item")
        with Horizontal():
            yield Button("批准本轮", id="intake-allow", disabled=True)
            yield Button("拒绝本轮", id="intake-deny", disabled=True)
            yield Button("推进", id="intake-advance", disabled=True)
            yield Button("取消批次", id="intake-cancel", disabled=True)
            yield Button("查看原件", id="intake-evidence", disabled=True)
            yield Button("返回", id="intake-back")
        yield Static("", id="intake-status", markup=False)
        with VerticalScroll():
            yield Static("", id="intake-detail", markup=False)
            yield Static("", id="intake-raw", markup=False)

    async def on_mount(self) -> None:
        await self._list()
        self.set_interval(0.8, self._poll)

    def _status(self, text: str) -> None:
        self.query_one("#intake-status", Static).update(text)

    def _enable(self, name: str, enabled: bool) -> None:
        self.query_one(f"#{name}", Button).disabled = not enabled

    async def _list(self, show: bool = False) -> None:
        try:
            info = await self.client.call("intake.list")
        except (RunError, OSError, ValueError, TimeoutError) as exc:
            self._status(f"登记样例不可用：{exc}。启动 Core 时指定 --intake-root。")
            return
        modules = self.query_one("#intake-module", Select)
        if modules.disabled:
            modules.set_options(
                (r["module"] + " · " + r["field"], r["module"]) for r in info["registered_modules"]
            )
            modules.disabled = False
            group = self.query_one("#intake-group", Select)
            if info["registered_model"]:
                group.set_options([("固定脚本", "script"), ("真实模型", "agent")])
                group.value = "script"
                group.disabled = False
        self.query_one("#intake-title", Static).update(
            f"登记样例 · {info['sample_root']} · "
            + ("实跑须逐轮审批" if info["registered_execution"] else "只预览 / 回读")
        )
        self._enable("intake-preview", True)
        self._enable("intake-submit", info["registered_execution"])
        if show:
            self._status(
                "最近批次：" + ("、".join(b["batch_id"] for b in info["batches"]) or "暂无")
            )

    def _switch(self, batch: str, item: str = "") -> None:
        self.generation += 1
        self.batch_key, self.item = batch, item
        self.view = None
        self.page = 1
        for name in ACTIONS:
            self._enable(name, False)
        self.query_one("#intake-detail", Static).update("正在读取 " + batch)
        self.query_one("#intake-raw", Static).update("")

    async def _poll(self) -> None:
        if self.busy or not self.batch_key or self.app.screen is not self:
            return
        await self._refresh()

    async def _refresh(self) -> None:
        generation = self.generation
        try:
            data = await self.client.call("intake.get", batch_id=self.batch_key, item_id=self.item)
        except (RunError, OSError, ValueError, TimeoutError) as exc:
            if self.is_attached and generation == self.generation:
                for name in ACTIONS:
                    self._enable(name, False)
                if self.view is None:
                    self.query_one("#intake-detail", Static).update(
                        f"无法读取批次：{self.batch_key}（{exc}）"
                    )
                self._status(f"暂无法读取批次：{exc}。仅重试读取，不重发操作。")
            return
        if not self.is_attached or generation != self.generation:
            return
        options = self.query_one("#intake-item", Select)
        old = [i["item_id"] for i in (self.view or {}).get("items", [])]
        new = [i["item_id"] for i in data["items"]]
        if old != new:
            options.set_options((i, i) for i in new)
        options.value = data["item"]["item_id"]
        self.view = data
        self.query_one("#intake-detail", Static).update(describe(data))
        slots = data["item"]["rounds"]
        slot = slots[-1] if slots else {}
        ticket = slot.get("approval", {})
        voting = bool(
            ticket
            and (slot["vote"] or {}).get("decision") == "pending"
            and ticket["expires"] > time()
            and not data["active"]
            and not data["cancelled"]
        )
        self._enable("intake-allow", voting and not data["preview"] and data["execution_enabled"])
        self._enable("intake-deny", voting and (data["preview"] or data["execution_enabled"]))
        self._enable(
            "intake-advance",
            not data["active"]
            and (
                not data["preview"]
                and data["execution_enabled"]
                or self.batch_key.startswith("preview-")
                and (slot.get("vote") or {}).get("decision") == "deny"
            ),
        )
        self._enable("intake-cancel", not data["cancelled"])
        self._enable("intake-evidence", any(r.get("evidence") for r in slots))

    async def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id != "intake-item" or not self.view or not isinstance(event.value, str):
            return
        if event.value != self.view["item"]["item_id"]:
            self._switch(self.batch_key, event.value)
            await self._refresh()

    async def _create(self, action: str) -> None:
        module = self.query_one("#intake-module", Select).value
        group = self.query_one("#intake-group", Select).value
        target = self.query_one("#intake-target", Input).value.strip()
        if not isinstance(module, str) or not isinstance(group, str) or not target:
            raise RunError("请先选择登记模块并填写目标")
        request = self.requests.setdefault((action, module, target, group), uuid4().hex)
        key = ("preview-" if action == "preview" else "sample-") + request
        self.query_one("#intake-key", Input).value = key
        self._switch(key)
        params = {"group": group} if action == "submit" else {}
        await self.client.call(
            f"intake.{action}", request_id=request, module=module, target=target, **params
        )
        await self._refresh()

    async def _decide(self, answer: str) -> None:
        if not self.view:
            return
        item = self.view["item"]
        slot = item["rounds"][-1]
        await self.client.call(
            "intake.decide",
            batch_id=self.batch_key,
            item_id=item["item_id"],
            round=slot["round"],
            run_id=slot["run_id"],
            plan_ref=slot["plan_ref"],
            action_hash=slot["approval"]["action_hash"],
            decision=answer,
        )
        self._status("决定已保存。需要推进时，请点「推进」。")
        await self._refresh()

    async def _evidence(self) -> None:
        if not self.view:
            return
        item = self.view["item"]
        slot = next(s for s in reversed(item["rounds"]) if s.get("evidence"))
        page = await self.client.call(
            "intake.evidence",
            batch_id=self.batch_key,
            item_id=item["item_id"],
            round=slot["round"],
            ref=slot["evidence"]["result_ref"],
            start=self.page,
        )
        self.query_one("#intake-raw", Static).update(
            f"本轮原件 · 第 {self.page} 行起（再次点击翻页）\n" + page["text"]
        )
        self.page = self.page + 20 if self.page + 20 <= page["total_lines"] else 1

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if self.busy:
            return
        self.busy = True
        try:
            match event.button.id:
                case "intake-list":
                    await self._list(show=True)
                case "intake-open":
                    key = self.query_one("#intake-key", Input).value.strip()
                    if not key:
                        raise RunError("请输入批次 ID")
                    self._switch(key)
                    await self._refresh()
                case "intake-preview":
                    await self._create("preview")
                case "intake-submit":
                    await self._create("submit")
                case "intake-allow":
                    await self._decide("allow")
                case "intake-deny":
                    await self._decide("deny")
                case "intake-advance" | "intake-cancel":
                    action = event.button.id.removeprefix("intake-")
                    await self.client.call(f"intake.{action}", batch_id=self.batch_key)
                    await self._refresh()
                case "intake-evidence":
                    await self._evidence()
                case "intake-back":
                    self.action_back()
        except (RunError, OSError, ValueError, TimeoutError) as exc:
            if self.is_attached:
                self._status(f"未收到操作结果：{exc}。先打开批次核对状态。")
        finally:
            self.busy = False

    def action_back(self) -> None:
        self.generation += 1
        self.app.pop_screen()
