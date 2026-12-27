import { useCallback } from "react";
import budgets from "../../../configs/workflow/budget-profiles.json";
import jdkProfiles from "../../../configs/workflow/jdk-profiles.json";
import { api } from "../api";
import type { Inspection, ManagedProject } from "../api";
import { EnvironmentPanel } from "../components/EnvironmentPanel";
import { ManagedWorkflowPanel } from "../components/ManagedWorkflowPanel";
import { useLoad } from "../hooks";
import { Notice, Panel, Status } from "../ui";

const steps = [
  ["复制并定版", "快照 SHA、工具与配置版本"], ["模块清点", "构建入口、reactor 与分析单元"],
  ["逐任务理解", "共享访问、并发边界与覆盖缺口"], ["设计触发场景", "入口、合法输入与业务断言"],
  ["准备环境", "健康检查、fixture 与隔离配置"], ["插桩计划与审核", "锚点、locmap 与审批"],
  ["控制扰动", "频率、seed 与超时限制"], ["构建并执行", "隔离构建、基线与并发试验"],
  ["采集质量与 RAPID", "命中率、轨迹完整性和算法输入"],
  ["候选与独立复核", "重新读取源码与证据"], ["汇总、报告、清理", "结论、证据清单与清理回执"],
];
const count = (value: number) => value.toLocaleString("en-US");

export function PlanPage({ inspection, runId, connected, managedProject, availability, active, onOpenRun }: {
  inspection: Inspection | null; runId: string; connected: boolean;
  managedProject: ManagedProject | null; availability: string; active: boolean; onOpenRun: (id: string) => void;
}) {
  const load = useCallback((signal: AbortSignal) => connected && runId
    ? api.modules(runId, signal) : Promise.resolve(null), [connected, runId]);
  const modules = useLoad(load);
  const tasks = connected && modules.data?.run_id === runId ? modules.data.run_tasks : [];
  const rows = inspection && ("units" in inspection
    ? inspection.units.flatMap((unit) => (unit.module_inventory?.length ? unit.module_inventory : [null])
      .map((module) => ({ unit: unit.unit_id, kind: unit.kind, module: module?.module_id ?? "—",
        path: module?.path ?? unit.root_path, detail: unit.note || unit.entrypoint || "—" })))
    : inspection.modules.map((module) => ({ unit: inspection.project_id, kind: "本地项目",
      module: module.value, path: module.path, detail: module.basis })));

  return <div className="page-stack">
    <ManagedWorkflowPanel project={managedProject} availability={availability} active={active} onOpenRun={onOpenRun} />
    <Panel title="11 步工作流">
      <p><Status value="plan-only" /> 此处展示固定计划，不代表任一步已执行。</p>
      <ol className="rail">{steps.map(([title, detail], index) => <li key={title}>
        <span className="step-number">{String(index + 1).padStart(2, "0")}</span>
        <div><strong>{title}</strong><small>{detail}</small></div>
      </li>)}</ol>
    </Panel>
    <Panel title="分析单元与模块">
      {rows?.length ? <div className="table-scroll"><table>
        <thead><tr><th>分析单元</th><th>类型</th><th>模块</th><th>路径</th><th>说明</th></tr></thead>
        <tbody>{rows.map((row, index) => <tr key={index}><td><code>{row.unit}</code></td><td>{row.kind}</td>
          <td>{row.module}</td><td><code>{row.path}</code></td><td>{row.detail}</td></tr>)}</tbody>
      </table></div> : <p>暂无预检模块。可在项目页读取目录清单；没有子模块的项目可能没有模块行。</p>}
      {connected && runId && <>
        <h3>Run 持久化任务</h3>
        {modules.message ? <Notice>{modules.message}</Notice> : tasks.length ? <div className="table-scroll"><table>
          <thead><tr><th>任务</th><th>单元路径</th><th>阶段</th><th>状态</th></tr></thead>
          <tbody>{tasks.map((task) => <tr key={task.task_id}><td><code>{task.task_id}</code></td>
            <td><code>{task.unit_path}</code></td><td>{task.stage}</td><td><Status value={task.status} /></td></tr>)}</tbody>
        </table></div> : <p>{modules.loading ? "正在读取任务…" : "暂无持久化任务。"}</p>}
      </>}
    </Panel>
    <EnvironmentPanel runId={runId} connected={connected} />
    <Panel title="模型预算硬闸门">
      <div className="grid-two">{budgets.map((budget) => <div className="inset" key={budget.profile_id}>
        <h3><code>{budget.profile_id}</code></h3>
        <p className="metric">{budget.global_max_requests} 次 / {count(budget.global_max_tokens)} Token</p>
        <p>最多 {budget.max_modules} 个模块 · {budget.max_turns} 轮 · 禁止跨阶段借用</p>
        <table><thead><tr><th>阶段</th><th>请求上限</th><th>Token 上限</th></tr></thead>
          <tbody>{budget.stages.filter((stage) => stage.max_requests > 0).map((stage) => <tr key={stage.stage}>
            <td><code>{stage.stage}</code></td><td>{stage.max_requests}</td><td>{count(stage.max_tokens)}</td>
          </tr>)}</tbody></table>
      </div>)}</div>
      <p>其余阶段为 0 次模型请求。重试及 Schema 修正计入预算；前置证据缺失时阻塞，超限时降级为 partial / blocked。</p>
    </Panel>
    <Panel title="JDK 配置矩阵">
      <div className="table-scroll"><table>
        <thead><tr><th>Profile</th><th>编译</th><th>目标字节码</th><th>应用运行时</th><th>工具 / RAPID</th><th>Java 8 运行时证据</th></tr></thead>
        <tbody>{jdkProfiles.map((jdk) => <tr key={jdk.profile_id}><td><code>{jdk.profile_id}</code></td>
          <td>{jdk.compile_jdk}</td><td>{jdk.target_bytecode} · major {jdk.class_major}</td><td>{jdk.runtime_jdk}</td>
          <td>{jdk.tool_jdk} / {jdk.rapid_jdk}</td><td>{jdk.java8_runtime_evidence ? "需该配置的实跑证据" : "不提供"}</td></tr>)}</tbody>
      </table></div>
      <p>M1a 默认用 JDK 17 运行 Java 8 目标字节码。矩阵是配置对比，实际证据以 Run 报告为准。</p>
    </Panel>
  </div>;
}
