"""A local project picker and read-only project workbench."""

import asyncio
import json
from collections.abc import Callable
from pathlib import Path

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import Button, Input, Select, Static

from concuragent.app.project_inspection import inspect_selected
from concuragent.contracts.project import ProjectSummary
from concuragent.contracts.run import RunError
from concuragent.domains.booking.evidence import load_booking_report
from concuragent.reports.booking import render_booking_report


class ProjectConfirm(ModalScreen[str | None]):
    CSS = """
    ProjectConfirm { align: center middle; }
    ProjectConfirm > Vertical { width: 78; max-width: 95%; height: auto; padding: 1 2;
        background: #182c3b; border: round #80e4d1; }
    ProjectConfirm Horizontal { height: auto; }
    """
    BINDINGS = [("escape", "close", "取消")]

    def __init__(self, path: str, ambiguous: bool = False) -> None:
        super().__init__(id="project-confirm")
        self.path, self.ambiguous = path, ambiguous

    def compose(self) -> ComposeResult:
        with Vertical():
            msg = "检测到路径。若要打开目录，请确认；若是问题，请取消后去掉路径再问。"
            yield Static(msg if self.ambiguous else "打开本地项目 · 确认后只读检查，不运行测试")
            yield Input(value=self.path, placeholder="项目的绝对路径", id="local-path")
            with Horizontal():
                yield Button("确认打开", id="confirm", variant="primary")
                yield Button("取消", id="dismiss")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self._open()

    def _open(self) -> None:
        value = self.query_one(Input).value.strip()
        if value:
            if len(value) > 1 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            self.dismiss(value)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "confirm":
            self._open()
        else:
            self.dismiss(None)

    def action_close(self) -> None:
        self.dismiss(None)


class ReportPicker(ModalScreen[str | None]):
    CSS = """
    ReportPicker { align: center middle; }
    ReportPicker > Vertical { width: 82; max-width: 95%; height: auto; padding: 1 2;
        background: #182c3b; border: round #80e4d1; }
    ReportPicker Horizontal { height: auto; }
    """
    BINDINGS = [("escape", "close", "取消")]

    def __init__(self, candidates: tuple[str, ...]) -> None:
        super().__init__(id="report-picker")
        self.candidates = candidates

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static("选择要只读核验的 JSON 报告（确认后才读盘，不执行测试）")
            if self.candidates:
                yield Select(
                    [(item, item) for item in self.candidates],
                    value=self.candidates[0],
                    id="report-select",
                )
            yield Input(
                value=self.candidates[0] if self.candidates else "",
                placeholder="项目内相对 JSON 路径，如 tests/evidence/report.json",
                id="report-path",
            )
            with Horizontal():
                yield Button("查看报告", id="open-report", variant="primary")
                yield Button("取消", id="cancel-report")

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "report-select" and isinstance(event.value, str):
            self.query_one("#report-path", Input).value = event.value

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self._submit()

    def _submit(self) -> None:
        value = self.query_one("#report-path", Input).value.strip()
        if value:
            self.dismiss(value)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "open-report":
            self._submit()
        else:
            self.dismiss(None)

    def action_close(self) -> None:
        self.dismiss(None)


def overview(summary: ProjectSummary) -> str:
    heading = (
        f"项目检查 · 仅本机读取\n{summary.resolved_root}\n\n"
        f"工程：{'Maven' if summary.build_files else '未识别构建类型'}"
    )
    if boot := summary.spring_boot:
        heading += f" / Spring Boot {boot.value}（{boot.path}）"
    java = summary.java_level
    return "\n".join(
        [
            heading,
            f"Java：{java.value}（{java.path} · {java.basis}）" if java else "Java：未找到明确声明",
            "构建文件：" + ("、".join(summary.build_files) or "未发现 Maven POM"),
            f"Maven 子模块：{len(summary.modules)}"
            + ("（检查范围受限）" if summary.partial else ""),
            *(f"  · {m.value}（{m.path} 声明）" for m in summary.modules),
            "",
            f"测试资料：{sum(m.kind == 'test' for m in summary.evidence_sources)} 个候选入口",
            f"历史资料：{sum(m.kind == 'historical_report' for m in summary.evidence_sources)} 份（未绑定当前版本）",
            "",
            "本次未执行动态测试",
            *summary.gaps,
        ]
    )


class ProjectScreen(Screen[None]):
    CSS = """
    ProjectScreen Horizontal { height: auto; }
    ProjectScreen Button { margin: 0 1; }
    ProjectScreen VerticalScroll { padding: 1 2; }
    """
    BINDINGS = [("escape", "back", "返回会话"), ("f3", "pick", "切换项目")]

    def __init__(self, path: str, open_samples: Callable[[], None]) -> None:
        super().__init__(id="project-workbench")
        self.path = path
        self.summary: ProjectSummary | None = None
        self.view_generation = 0
        self.open_samples = open_samples

    def compose(self) -> ComposeResult:
        with Horizontal():
            yield Button("切换项目", id="switch-project")
            yield Button("查看依据", id="project-materials", disabled=True)
            yield Button("选择报告", id="project-report", disabled=True)
            yield Button("生成送测清单", id="project-manifest", disabled=True)
            yield Button("登记样例", id="project-samples")
            yield Button("返回问答", id="project-back")
        with VerticalScroll():
            yield Static("", id="project-summary", markup=False)
            yield Static("", id="project-detail", markup=False)

    def on_mount(self) -> None:
        self._load(self.path)

    def _load(self, path: str) -> None:
        self.path = path
        self.view_generation += 1
        self.summary = None
        self.query_one("#project-summary", Static).update(f"正在只读检查：{path}")
        self.query_one("#project-detail", Static).update("")
        for key in ("project-materials", "project-report", "project-manifest"):
            self.query_one(f"#{key}", Button).disabled = True
        self.run_worker(
            self.inspect(path, self.view_generation), group="inspection", exclusive=True
        )

    async def inspect(self, path: str, generation: int) -> None:
        try:
            result = await asyncio.to_thread(inspect_selected, Path(path))
            content = overview(result)
        except (RunError, OSError, ValueError) as exc:
            result = None
            content = f"无法打开项目：{exc}\n{path}\n本次未执行动态测试。请检查路径或访问权限。"
        except Exception as exc:  # pragma: no cover - defensive late-worker boundary
            # A cancelled or late worker must never make the active project screen fail.
            # The generation check below discards its result; the original exception is
            # still surfaced as a readable local inspection error when it is current.
            result = None
            content = f"无法完成项目检查：{exc}\n{path}\n本次未执行动态测试。"
        if (
            not self.is_attached or self.view_generation != generation
        ):  # pragma: no cover - late UI response
            return
        self.summary = result
        self.query_one("#project-summary", Static).update(content)
        for key in ("project-materials", "project-report", "project-manifest"):
            self.query_one(f"#{key}", Button).disabled = result is None

    def action_pick(self) -> None:
        self.app.push_screen(ProjectConfirm(""), self._picked)

    def _picked(self, path: str | None) -> None:
        if path:
            self._load(path)

    def _report_picked(self, relative_path: str | None) -> None:
        if not relative_path or self.summary is None:
            return
        summary = self.summary
        generation = self.view_generation
        self.query_one("#project-detail", Static).update(f"正在只读核验报告：{relative_path}")
        self.run_worker(
            self._read_report(summary, relative_path, generation),
            group="report",
            exclusive=True,
        )

    async def _read_report(
        self, summary: ProjectSummary, relative_path: str, generation: int
    ) -> None:
        try:
            review = await asyncio.to_thread(
                load_booking_report,
                Path(summary.resolved_root),
                relative_path,
                expected_project_id=summary.project_id,
            )
            text = render_booking_report(review)
        except (RunError, OSError, ValueError) as exc:
            text = f"无法核验报告：{exc}\n{relative_path}\n本次未执行动态测试。"
        if not self.is_attached or self.view_generation != generation:
            return
        self.query_one("#project-detail", Static).update(text)

    def action_back(self) -> None:
        self.view_generation += 1
        self.app.pop_screen()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        detail = self.query_one("#project-detail", Static)
        match event.button.id:
            case "switch-project":
                self.action_pick()
            case "project-back":
                self.action_back()
            case "project-samples":
                self.open_samples()
            case "project-materials" if self.summary:
                lines = [
                    f"{'历史资料（本次未验证）' if m.kind == 'historical_report' else '测试入口候选'} · {m.path}"
                    for m in self.summary.evidence_sources
                ]
                detail.update("\n".join(lines) if lines else "限定范围内未找到测试资料。")
            case "project-report" if self.summary:
                candidates = tuple(
                    m.path for m in self.summary.evidence_sources if m.kind == "historical_report"
                )
                self.app.push_screen(ReportPicker(candidates), self._report_picked)
            case "project-manifest" if self.summary:
                data = self.summary.model_dump(mode="json")
                data.update(execution="not_started", target="", approved_entry="", environment="")
                text = json.dumps(data, indent=2, ensure_ascii=False)
                self.app.copy_to_clipboard(text)
                detail.update("已生成接入草稿；需补齐目标、入口与环境。\n" + text)
