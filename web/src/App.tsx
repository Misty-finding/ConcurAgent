import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { api, BffError } from "./api";
import type { Inspection, Mode } from "./api";
import { ManagedWorkflowPanel } from "./components/ManagedWorkflowPanel";
import { RunPicker } from "./components/RunPicker";
import { useLoad, useRunEvents } from "./hooks";
import { LiveRunPage } from "./pages/LiveRunPage";
import type { ControlKeys } from "./pages/LiveRunPage";
import { ProjectsPage } from "./pages/ProjectsPage";
import { ReportPage } from "./pages/ReportPage";
import { Notice, runProgressLabel, Status } from "./ui";

const PlanPage = lazy(() => import("./pages/PlanPage").then(({ PlanPage }) => ({ default: PlanPage })));
type Page = "analysis" | "history";
const stages: Record<string, string> = {
  approval: "待启动", preflight: "运行预检", environment: "准备环境", build: "构建应用",
  run: "执行试验", rapid: "分析轨迹", cleanup: "清理资源", report: "保存报告", recovery: "恢复对账",
};
const terminalRecords = new Set(["completed", "failed", "partial", "cancelled"]);

function validRunId(id: string) {
  return /^[^/\\\u0000-\u001f\u007f]+$/.test(id) && id !== "." && id !== "..";
}

function restoredView(): { page: Page; id: string } {
  const state = window.history.state;
  const id: unknown = state?.runId;
  return { page: state?.workbenchPage === "history" ? "history" : "analysis",
    id: typeof id === "string" && validRunId(id) ? id : "" };
}

function useSession() {
  const [mode, setMode] = useState<Mode>("offline");
  const [probing, setProbing] = useState(true);
  const [message, setMessage] = useState("");
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let controller: AbortController;
    const check = async () => {
      controller?.abort();
      const current = new AbortController();
      controller = current;
      try {
        const session = await api.session(current.signal);
        if (current.signal.aborted) return;
        setMode(session.mode);
        setMessage("");
      } catch (error) {
        if (current.signal.aborted) return;
        setMode("offline");
        setMessage(error instanceof BffError && error.status === 401
          ? "BFF 未授权此浏览器，请通过本地启动器建立会话。"
          : "未取得 BFF 会话。请检查本地服务与代理设置。");
      } finally {
        if (!current.signal.aborted) setProbing(false);
      }
    };
    void check();
    const interval = window.setInterval(() => void check(), 15000);
    return () => { window.clearInterval(interval); controller?.abort(); };
  }, [attempt]);
  return { mode, probing, message, attempt, reconnect: () => { setProbing(true); setAttempt((value) => value + 1); } };
}

function RunWorkspace({ id, page, mode }: {
  id: string; page: Page; mode: Mode;
}) {
  const [revision, setRevision] = useState(0);
  const [hasRead, setHasRead] = useState(false);
  const controlKeys = useRef<ControlKeys>({});
  const progressHeading = useRef<HTMLHeadingElement>(null);
  const load = useCallback((signal: AbortSignal) => mode !== "offline" && id
    ? api.run(id, signal) : Promise.resolve(null), [id, mode]);
  const result = useLoad(load, String(revision));
  const run = mode !== "offline" ? result.data ?? null : null;
  const unavailable = result.error instanceof BffError && [401, 403, 404].includes(result.error.status);
  // A transient snapshot failure must not reset the event stream or its replay cursor.
  const stream = useRunEvents(id, mode !== "offline" && !unavailable && (run !== null || hasRead));
  const refresh = useCallback(() => setRevision((value) => value + 1), []);
  const snapshotCursor = run?.event_cursor;

  useEffect(() => { progressHeading.current?.focus(); }, [id, page]);

  useEffect(() => {
    if (mode === "offline" || unavailable) setHasRead(false);
    else if (run) {
      setHasRead(true);
      // Store only an ID confirmed by the read API, without changing the URL.
      if (window.history.state?.runId !== run.run_id || window.history.state?.workbenchPage !== page) {
        window.history.replaceState({ workbenchPage: page, runId: run.run_id }, "");
      }
    }
  }, [mode, page, run, unavailable]);

  useEffect(() => {
    if (mode === "offline" || unavailable || stream.cursor <= (snapshotCursor ?? 0)) return;
    const timer = window.setTimeout(refresh, 200);
    return () => window.clearTimeout(timer);
  }, [mode, refresh, snapshotCursor, stream.cursor, unavailable]);

  if (mode === "offline") return <Notice>连接本机服务后可继续查看这次分析。</Notice>;
  const recoveryUnknown = run?.attempts?.some((attempt) => attempt.status === "unknown") ||
    run?.operations.some((operation) => operation.state === "unknown") ||
    stream.events.some((event) => event.type === "attempt_recovered" && event.status === "unknown");
  const workflowStatus = run?.kind === "legacy" ? null : run?.workflow_status;
  // LiveRunPage also serves older BFFs. Only a workflow snapshot can confirm an active run.
  const liveRun = run && run.status === "running" && workflowStatus !== "running"
    ? { ...run, status: workflowStatus ?? "unknown" } : run;
  const stage = run?.current_stage;

  return <section className="page-stack" aria-label="已选运行">
    <section className="panel">
      <h2 ref={progressHeading} tabIndex={-1}>运行进度</h2>
      {run && <p role="status" className="run-progress"><strong>{runProgressLabel(run.status, workflowStatus)}</strong>
        {workflowStatus === "running" && stage && <span> · {Object.hasOwn(stages, stage) ? stages[stage] : stage}</span>}
      </p>}
      <p className="run-identity">Run <code>{id}</code></p>
      {result.error ? <Notice>{result.error instanceof BffError && result.error.code === "run_not_found"
        ? "未找到此 Run，或它不在 BFF 当前根目录范围内。" : result.message}</Notice>
        : result.loading && !run && <p role="status">正在读取运行记录…</p>}
      {!!result.error && <button type="button" onClick={refresh} disabled={result.loading}>重试读取运行记录</button>}
      {recoveryUnknown && <Notice>有工作流回执未确认，请核对恢复事件和回执。</Notice>}
    </section>
    {run && <ReportPage mode={mode} runId={id} finished={terminalRecords.has(run.status)} reportEvent={stream.reportEvent} />}
    {run && liveRun && <details className="panel detail-group">
      <summary>查看运行详情</summary>
      <div className="run-summary">
        <span>记录状态 <code>{run.status}</code></span>
        <span>版本 <code>{run.revision}</code></span><code>{run.root}</code>
        {workflowStatus ? <>
          <span>快照状态 <Status value={workflowStatus} /></span>
          {stage && <span>快照阶段 <code>{stage}</code></span>}
        </> : <span>没有工作流状态快照，无法确认 worker 是否在执行。</span>}
        {snapshotCursor !== undefined && <span>快照游标 <code>{snapshotCursor}</code>
          {stream.cursor < snapshotCursor ? " · 事件正在追赶快照" :
            stream.cursor > snapshotCursor ? " · 快照等待同步" : ""}</span>}
        <button type="button" onClick={refresh} disabled={result.loading}>刷新当前 Run</button>
      </div>
      <LiveRunPage mode={mode} run={liveRun} stream={stream} keys={controlKeys.current} refresh={refresh} />
    </details>}
  </section>;
}

export function App() {
  const [initial] = useState(restoredView);
  const [page, setPage] = useState(initial.page);
  const [analysisRun, setAnalysisRun] = useState(initial.page === "analysis" ? initial.id : "");
  const [historyRun, setHistoryRun] = useState(initial.page === "history" ? initial.id : "");
  const [inspection, setInspection] = useState<Inspection | null>(null);
  const [runInput, setRunInput] = useState(historyRun);
  const [showDetails, setShowDetails] = useState(false);
  const [showPlan, setShowPlan] = useState(false);
  const planDetails = useRef<HTMLDetailsElement>(null);
  const pageHeading = useRef<HTMLHeadingElement>(null);
  const runId = page === "analysis" ? analysisRun : historyRun;
  const session = useSession();
  const connected = session.mode !== "offline";
  const canOpen = connected && validRunId(runInput.trim());
  // This route is absent on default and legacy-control BFFs; session.mode alone cannot enable M1a.
  const discover = useCallback((signal: AbortSignal) => session.mode === "read_only"
    ? api.managedProject(signal) : Promise.resolve(null), [session.mode]);
  const capability = useLoad(discover, String(session.attempt));
  const project = session.mode === "read_only" && !session.probing && !capability.loading
    ? capability.data ?? null : null;
  const availability = session.probing || (connected && capability.loading) ? "正在检查分析入口…"
    : !connected ? "连接本机服务后可开始分析。"
    : capability.message ? "无法确认分析入口，请重新检查连接。"
    : "本机服务未开放新建分析。可查看历史报告或读取项目详情。";

  function navigate(next: Page) {
    if (page === next) return;
    window.history.replaceState({ workbenchPage: next }, "");
    setPage(next);
  }

  function openHistory(id: string) {
    if (!connected || !validRunId(id)) return;
    if (id !== historyRun) window.history.replaceState({ workbenchPage: "history" }, "");
    setHistoryRun(id);
    setRunInput(id);
  }

  function chooseRun(event: FormEvent) {
    event.preventDefault();
    openHistory(runInput.trim());
  }

  function newPlan() {
    window.history.replaceState({ workbenchPage: "analysis" }, "");
    setAnalysisRun("");
  }

  function openPlanDetails() {
    setShowPlan(true);
    planDetails.current?.querySelector("summary")?.focus();
  }

  return <>
    <header className="topbar">
      <div className="brand"><span className="brand-mark" aria-hidden="true">CA</span> ConcurAgent</div>
      <nav aria-label="工作台页面">
        <button type="button" aria-current={page === "analysis" ? "page" : undefined} onClick={() => navigate("analysis")}>分析工作台</button>
        <button type="button" aria-current={page === "history" ? "page" : undefined} onClick={() => navigate("history")}>历史报告</button>
      </nav>
      <div className="connection" aria-live="polite">
        <span className={`badge ${connected ? "info" : "amber"}`}>
          {session.probing ? "连接中…" : connected ? "本机服务已连接" : "离线预览"}
        </span>
        {(!connected || !!capability.message) && <button type="button" onClick={session.reconnect} disabled={session.probing}>检查连接</button>}
      </div>
    </header>
    <main>
      <div className="page-heading">
        <div><p className="eyebrow">CONCURRENCY WORKBENCH</p><h1 ref={pageHeading} tabIndex={-1}>{page === "analysis" ? "并发分析工作台" : "历史报告"}</h1></div>
      </div>
      {session.mode === "offline" && session.message && <Notice>{session.message}</Notice>}
      <div className="page-stack">
        <div hidden={page !== "analysis"}>
          <ManagedWorkflowPanel project={project} availability={availability} active={page === "analysis"}
            hasRun={!!analysisRun} onNewPlan={newPlan} onOpenRun={setAnalysisRun} />
        </div>
        {page === "history" && <div hidden={!!historyRun}>
          <RunPicker connected={connected} probing={session.probing} onOpen={openHistory}>
            <form className="run-picker history-id" onSubmit={chooseRun}>
              <label>已有 Run ID<input className="mono" autoComplete="off" value={runInput}
                onChange={(event) => setRunInput(event.target.value)} placeholder="输入 Run ID" /></label>
              <button disabled={!canOpen}>打开 Run</button>
            </form>
          </RunPicker>
        </div>}
        {page === "history" && historyRun && <div className="toolbar">
          <button type="button" onClick={() => {
            window.history.replaceState({ workbenchPage: "history" }, "");
            setHistoryRun("");
            pageHeading.current?.focus();
          }}>返回运行列表</button>
        </div>}
        {runId && <RunWorkspace key={runId} id={runId} mode={session.mode} page={page} />}
        {(page === "analysis" || !!historyRun) && <details className="panel detail-group" open={showDetails}
          onToggle={(event) => setShowDetails(event.currentTarget.open)}>
          <summary>查看项目与计划详情</summary>
          {showDetails && <div className="page-stack">
            <ProjectsPage mode={session.mode} inspection={inspection} onInspection={setInspection} onPlan={openPlanDetails} />
            <details ref={planDetails} open={showPlan} onToggle={(event) => setShowPlan(event.currentTarget.open)}>
              <summary>分析计划与模块</summary>
              {showPlan && <Suspense fallback={<p role="status">正在加载计划详情…</p>}>
                <PlanPage inspection={inspection} runId={runId} connected={connected} />
              </Suspense>}
            </details>
          </div>}
        </details>}
      </div>
    </main>
  </>;
}
