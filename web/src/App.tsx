import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { api, BffError } from "./api";
import type { Inspection, Mode } from "./api";
import { RunPicker } from "./components/RunPicker";
import { useLoad, useRunEvents } from "./hooks";
import { LiveRunPage } from "./pages/LiveRunPage";
import type { ControlKeys } from "./pages/LiveRunPage";
import { PlanPage } from "./pages/PlanPage";
import { ProjectsPage } from "./pages/ProjectsPage";
import { ReportPage } from "./pages/ReportPage";
import { Notice, Status } from "./ui";

const pages = {
  projects: ["项目", "本地项目预检"], plan: ["计划", "分析计划"],
  live: ["实时运行", "Run 实时记录"], report: ["报告", "结论与证据"],
} as const;
type Page = keyof typeof pages;
const modes = { offline: "离线预览 · 未连接 BFF", read_only: "read_only", control: "control" };

function validRunId(id: string) {
  return /^[^/\\\u0000-\u001f\u007f]+$/.test(id) && id !== "." && id !== "..";
}

function restoredRunId() {
  const id: unknown = window.history.state?.runId;
  return typeof id === "string" && validRunId(id) ? id : "";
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

function RunWorkspace({ id, page, mode, probing, selection }: {
  id: string; page: Page; mode: Mode; probing: boolean; selection: number;
}) {
  const [revision, setRevision] = useState(0);
  const [hasRead, setHasRead] = useState(false);
  const controlKeys = useRef<ControlKeys>({});
  const load = useCallback((signal: AbortSignal) => mode !== "offline" && id
    ? api.run(id, signal) : Promise.resolve(null), [id, mode]);
  const result = useLoad(load, `${revision}:${selection}`);
  const run = mode !== "offline" ? result.data ?? null : null;
  const unavailable = result.error instanceof BffError && [401, 403, 404].includes(result.error.status);
  // A transient snapshot failure must not reset the event stream or its replay cursor.
  const stream = useRunEvents(id, mode !== "offline" && !unavailable && (run !== null || hasRead));
  const refresh = useCallback(() => setRevision((value) => value + 1), []);
  const snapshotCursor = run?.event_cursor;

  useEffect(() => {
    if (mode === "offline" || unavailable) setHasRead(false);
    else if (run) {
      setHasRead(true);
      // Store only an ID confirmed by the read API, without changing the URL.
      if (window.history.state?.runId !== run.run_id) window.history.replaceState({ runId: run.run_id }, "");
    }
  }, [mode, run, unavailable]);

  useEffect(() => {
    if (mode === "offline" || unavailable || stream.cursor <= (snapshotCursor ?? 0)) return;
    const timer = window.setTimeout(refresh, 200);
    return () => window.clearTimeout(timer);
  }, [mode, refresh, snapshotCursor, stream.cursor, unavailable]);

  const showRun = page === "live" || page === "report";
  if (!id || mode === "offline") {
    return showRun ? <Notice>{probing ? "正在检查 BFF 会话…" : mode === "offline"
      ? "离线预览不包含 Run、事件或结论。连接 BFF 后可读取已有 Run。"
      : "在上方浏览 Run 列表或输入已有 Run ID。"}</Notice> : null;
  }
  const recoveryUnknown = run?.attempts?.some((attempt) => attempt.status === "unknown") ||
    run?.operations.some((operation) => operation.state === "unknown") ||
    stream.events.some((event) => event.type === "attempt_recovered" && event.status === "unknown");
  const workflowStatus = run?.kind === "legacy" ? null : run?.workflow_status;
  // LiveRunPage also serves older BFFs. Only a workflow snapshot can confirm an active run.
  const liveRun = run && run.status === "running" && workflowStatus !== "running"
    ? { ...run, status: workflowStatus ?? "unknown" } : run;

  return <>
    {showRun && <>
      <div className="run-summary">
        <span>Run <code>{id}</code></span>
        {run && <>
          <span>记录状态 <code>{run.status}</code></span>
          <span>版本 <code>{run.revision}</code></span><code>{run.root}</code>
        </>}
        <button type="button" onClick={refresh} disabled={result.loading}>刷新当前 Run</button>
      </div>
      {result.error ? <Notice>{result.error instanceof BffError && result.error.code === "run_not_found"
        ? "未找到此 Run，或它不在 BFF 当前根目录范围内。" : result.message}</Notice>
        : result.loading && <Notice>{run ? "正在刷新 Run 快照…" : "正在读取持久化 Run…"}</Notice>}
      {run && <div className="run-summary">
        {workflowStatus ? <>
          <span>快照状态 <Status value={workflowStatus} /></span>
          {run.current_stage && <span>快照阶段 <code>{run.current_stage}</code></span>}
        </> : <span>没有工作流状态快照，无法确认 worker 是否在执行。</span>}
        {snapshotCursor !== undefined && <span>快照游标 <code>{snapshotCursor}</code>
          {stream.cursor < snapshotCursor ? " · 事件正在追赶快照" :
            stream.cursor > snapshotCursor ? " · 快照等待同步" : ""}</span>}
      </div>}
      {recoveryUnknown && <Notice>有工作流回执未确认，请核对恢复事件和回执。</Notice>}
    </>}
    {liveRun && <div hidden={page !== "live"}>
      <LiveRunPage mode={mode} run={liveRun} stream={stream} keys={controlKeys.current} refresh={refresh} />
    </div>}
    {run && page === "report" && <ReportPage mode={mode} runId={id} reportEvent={stream.reportEvent} />}
  </>;
}

export function App() {
  const [runId, setRunId] = useState(restoredRunId);
  const [page, setPage] = useState<Page>(runId ? "live" : "projects");
  const [inspection, setInspection] = useState<Inspection | null>(null);
  const [runInput, setRunInput] = useState(runId);
  const [selection, setSelection] = useState(0);
  const session = useSession();
  const connected = session.mode !== "offline";
  const canOpen = connected && validRunId(runInput.trim());
  // This route is absent on default and legacy-control BFFs; session.mode alone cannot enable M1a.
  const discover = useCallback((signal: AbortSignal) => session.mode === "read_only"
    ? api.managedProject(signal) : Promise.resolve(null), [session.mode]);
  const capability = useLoad(discover, String(session.attempt));
  const project = session.mode === "read_only" && !session.probing && !capability.loading
    ? capability.data ?? null : null;
  const availability = session.probing ? "正在检查 BFF 会话…"
    : !connected ? "离线预览。连接启用了受管 M1a 的 BFF 后可预览和审批 Core 的计划。"
    : capability.loading ? "正在检查受管 M1a 入口…"
    : capability.message ? `无法确认受管 M1a 入口。${capability.message} 可在顶部重新检查连接。`
    : "此 BFF 未启用受管 M1a。静态计划和已有 Run 仍可查看。";

  function openRun(id: string, showLive: boolean) {
    if (!validRunId(id)) return;
    setRunId(id);
    setRunInput(id);
    if (id === runId) setSelection((value) => value + 1);
    if (showLive) setPage("live");
  }

  function chooseRun(event: FormEvent) {
    event.preventDefault();
    if (connected) openRun(runInput.trim(), page === "projects");
  }

  return <>
    <header className="topbar">
      <div className="brand"><span className="brand-mark" aria-hidden="true">CA</span> ConcurAgent</div>
      <nav aria-label="工作台页面">{Object.entries(pages).map(([id, [label]]) => <button type="button"
        key={id} aria-current={page === id ? "page" : undefined} onClick={() => setPage(id as Page)}>{label}</button>)}</nav>
      <div className="connection" aria-live="polite">
        <span className={`badge ${session.mode === "offline" ? "amber" : "info"}`}>{modes[session.mode]}</span>
        {project && <span className="badge info">受管 M1a 已启用</span>}
        <button type="button" onClick={session.reconnect} disabled={session.probing}>
          {session.probing ? "连接中…" : "检查连接"}</button>
      </div>
    </header>
    <main>
      <div className="page-heading"><div><p className="eyebrow">CONCURRENCY WORKBENCH</p><h1>{pages[page][1]}</h1></div>
        <form className="run-picker" onSubmit={chooseRun}>
          <label>已有 Run ID<input className="mono" autoComplete="off" value={runInput}
            onChange={(event) => setRunInput(event.target.value)} placeholder="输入 Run ID" /></label>
          <button disabled={!canOpen}>打开 Run</button>
        </form>
      </div>
      {session.mode === "offline" && session.message && <Notice>{session.message}</Notice>}
      <div className="page-stack">
        <RunPicker connected={connected} probing={session.probing} selected={runId}
          onOpen={(id) => { if (connected) openRun(id, true); }} />
        <div>
          <div className="page-stack" hidden={page !== "projects"}>
            {project && <div className="panel">
              <p>Core 已选定 <code>{project.root}</code> 下的 <code>{project.unit_id}</code> 分析单元。</p>
              <button type="button" onClick={() => setPage("plan")}>查看受管 M1a 计划入口 →</button>
            </div>}
            <ProjectsPage mode={session.mode} inspection={inspection} onInspection={setInspection} onPlan={() => setPage("plan")} />
          </div>
          <div hidden={page !== "plan"}>
            <PlanPage inspection={inspection} runId={runId} connected={connected && page === "plan"}
              managedProject={project} availability={availability} active={page === "plan"}
              onOpenRun={(id) => openRun(id, true)} />
          </div>
          <RunWorkspace key={runId} id={runId} mode={session.mode} page={page}
            probing={session.probing} selection={selection} />
        </div>
      </div>
    </main>
  </>;
}
