import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { api, BffError } from "./api";
import type { Inspection, Mode } from "./api";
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
  return { mode, probing, message, reconnect: () => { setProbing(true); setAttempt((value) => value + 1); } };
}

function RunWorkspace({ id, page, mode }: { id: string; page: Page; mode: Mode }) {
  const [revision, setRevision] = useState(0);
  const controlKeys = useRef<ControlKeys>({});
  const load = useCallback((signal: AbortSignal) => mode !== "offline" && id
    ? api.run(id, signal) : Promise.resolve(null), [id, mode, revision]);
  const result = useLoad(load);
  const run = mode !== "offline" ? result.data ?? null : null;
  const stream = useRunEvents(id, run !== null);
  const cursor = stream.cursor;
  useEffect(() => {
    if (!cursor) return;
    const timer = window.setTimeout(() => setRevision((value) => value + 1), 200);
    return () => window.clearTimeout(timer);
  }, [cursor]);

  if (!id || mode === "offline" || (!run && (page === "live" || page === "report"))) {
    return page === "live" || page === "report" ? <Notice>{mode === "offline"
      ? "离线预览不包含 Run、事件或结论。连接 BFF 后打开已有 Run。"
      : !id ? "在上方输入已有 Run ID。"
      : result.message || "正在读取持久化 Run…"}</Notice> : null;
  }
  if (!run) return null;
  return <>
    {(page === "live" || page === "report") && <div className="run-summary">
      <Status value={run.status} /><span>Run <code>{run.run_id}</code></span>
      <span>版本 <code>{run.revision}</code></span><code>{run.root}</code>
    </div>}
    <div hidden={page !== "live"}>
      <LiveRunPage mode={mode} run={run} stream={stream} keys={controlKeys.current}
        refresh={() => setRevision((value) => value + 1)} />
    </div>
    {page === "report" && <ReportPage mode={mode} runId={id} reportEvent={stream.reportEvent} />}
  </>;
}

export function App() {
  const [page, setPage] = useState<Page>("projects");
  const [inspection, setInspection] = useState<Inspection | null>(null);
  const [runInput, setRunInput] = useState("");
  const [runId, setRunId] = useState("");
  const session = useSession();
  const validRunId = /^[^/\\]+$/.test(runInput.trim()) && ![".", ".."].includes(runInput.trim());
  function chooseRun(event: FormEvent) {
    event.preventDefault();
    if (!validRunId || session.mode === "offline") return;
    setRunId(runInput.trim());
    if (page === "projects") setPage("live");
  }

  return <>
    <header className="topbar">
      <div className="brand"><span className="brand-mark" aria-hidden="true">CA</span> ConcurAgent</div>
      <nav aria-label="工作台页面">{Object.entries(pages).map(([id, [label]]) => <button type="button"
        key={id} aria-current={page === id ? "page" : undefined} onClick={() => setPage(id as Page)}>{label}</button>)}</nav>
      <div className="connection" aria-live="polite">
        <span className={`badge ${session.mode === "offline" ? "amber" : "info"}`}>{modes[session.mode]}</span>
        <button type="button" onClick={session.reconnect} disabled={session.probing}>
          {session.probing ? "连接中…" : "检查连接"}</button>
      </div>
    </header>
    <main>
      <div className="page-heading"><div><p className="eyebrow">CONCURRENCY WORKBENCH</p><h1>{pages[page][1]}</h1></div>
        <form className="run-picker" onSubmit={chooseRun}>
          <label>已有 Run ID<input className="mono" autoComplete="off" value={runInput}
            onChange={(event) => setRunInput(event.target.value)} placeholder="输入 Run ID" /></label>
          <button disabled={!validRunId || session.mode === "offline"}>打开 Run</button>
        </form>
      </div>
      {session.mode === "offline" && session.message && <Notice>{session.message}</Notice>}
      <div hidden={page !== "projects"}><ProjectsPage mode={session.mode} inspection={inspection}
        onInspection={setInspection} onPlan={() => setPage("plan")} /></div>
      {page === "plan" && <PlanPage inspection={inspection} runId={runId} connected={session.mode !== "offline"} />}
      <RunWorkspace key={runId} id={runId} mode={session.mode} page={page} />
    </main>
  </>;
}
