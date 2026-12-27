import { useCallback, useEffect, useRef, useState } from "react";
import { api, BffError, errorText } from "../api";
import type { ManagedApproval, ManagedPreview, ManagedProject } from "../api";
import { useLoad } from "../hooks";
import { Notice, Panel } from "../ui";

type Review = {
  preview: ManagedPreview;
  approval?: ManagedApproval;
  approveKey?: string;
  startKey?: string;
  startUnconfirmed?: boolean;
  invalid?: string;
};

const rejected = new Set([
  "stale_plan", "stale_approval", "workflow_plan_blocked", "unknown_approval", "request_id_conflict", "approval_consumed",
]);
const key = () => crypto.randomUUID().replaceAll("-", "");

function ExactPlan({ preview }: { preview: ManagedPreview }) {
  const { plan, plan_digest } = preview;
  return <>
    <h3>Core 返回的计划</h3>
    <dl className="facts">
      <dt>计划 SHA-256</dt><dd><code>{plan_digest}</code></dd>
      <dt>分析单元</dt><dd><code>{plan.unit.root_path}</code></dd>
      <dt>源快照指纹</dt><dd><code>{plan.source_fingerprint}</code></dd>
      <dt>构建镜像 / JDK</dt><dd><code>{plan.image_id}</code> · {plan.jdk_profile_id} · major {plan.class_major}</dd>
      <dt>场景入口</dt><dd><code>{plan.scenario.entry}</code></dd>
      <dt>环境</dt><dd><code>{plan.environment.profile}</code> · {plan.environment.healthchecks.join(" / ")}
        {plan.environment.bootstrap_required && " · 需要初始化"}</dd>
      <dt>Fixture SHA-256</dt><dd><code>{plan.environment.fixture_digest}</code></dd>
      <dt>任务顺序</dt><dd><code>{plan.tasks.join(" → ")}</code></dd>
      <dt>审批动作</dt><dd><code>{plan.approval_action}</code></dd>
    </dl>
    <h3>执行影响与证据引用</h3>
    <div className="grid-two">{plan.actions.map((action) => <div className="inset" key={action.id}>
      <h3><code>{action.id}</code></h3><p>{action.impact}</p>
      <ul>{action.evidence.map((path) => <li key={path}><code>{path}</code></li>)}</ul>
    </div>)}</div>
    <details><summary>完整计划（模块、环境、场景与插桩核对）</summary>
      <pre className="evidence-text">{JSON.stringify(plan, null, 2)}</pre>
    </details>
    {!!plan.blockers.length && <Notice>计划有阻塞项，无法批准：<code>{plan.blockers.join(" · ")}</code></Notice>}
  </>;
}

export function ManagedWorkflowPanel({ project, availability, active, onOpenRun }: {
  project: ManagedProject | null; availability: string; active: boolean; onOpenRun: (id: string) => void;
}) {
  const [selected, setSelected] = useState<Review | null>(null);
  const [busy, setBusy] = useState("");
  const [message, setMessage] = useState("");
  const [revision, setRevision] = useState(0);
  const [, updateClock] = useState(0);
  const pending = useRef(false);
  const review = project && selected?.preview.plan.root === project.root ? selected : null;
  const approval = review?.approval;
  const expiry = approval ? Date.parse(approval.expires_at) : 0;
  const expired = !!approval && expiry <= Date.now();
  const load = useCallback((signal: AbortSignal) => active && project
    ? api.managedApprovals(project, signal) : Promise.resolve([]), [active, project]);
  const approvals = useLoad(load, String(revision));
  const refresh = () => setRevision((value) => value + 1);

  useEffect(() => {
    if (!expiry) return;
    const timer = window.setTimeout(() => updateClock((value) => value + 1), Math.max(0, expiry - Date.now()));
    return () => window.clearTimeout(timer);
  }, [expiry]);

  async function perform(label: string, action: () => Promise<void>, attempt?: Review) {
    if (!active || !project || pending.current) return;
    pending.current = true;
    setBusy(label);
    setMessage("");
    try {
      await action();
    } catch (error) {
      const code = error instanceof BffError ? error.code : "";
      const terminal = !!attempt && rejected.has(code);
      const uncertain = !!attempt?.startKey && (!(error instanceof BffError) || error.status >= 500);
      if (attempt) setSelected({ ...attempt, invalid: terminal ? code : undefined,
        startUnconfirmed: !terminal && (attempt.startUnconfirmed || uncertain) });
      if (terminal) refresh();
      setMessage(`${errorText(error)}${code === "approval_consumed" ? "。此审批已用于启动。"
        : terminal ? "。此计划或审批已不可用于启动，请重新预览并审批。"
        : code === "run_busy" ? "。已有运行或本地实验室正在使用中，请稍后重试。"
        : uncertain ? "。启动结果未确认，请在此重试原请求。"
        : code === "csrf_required" || (error instanceof BffError && error.status === 401)
          ? "。请检查 BFF 连接后重试原请求。" : ""}`);
    } finally {
      pending.current = false;
      setBusy("");
    }
  }

  function previewPlan() {
    if (!project || review?.startUnconfirmed) return;
    void perform("正在读取计划…", async () => {
      setSelected(null);
      setSelected({ preview: await api.managedPlan(project) });
    });
  }

  function approvePlan() {
    if (!project || !review || review.approval || review.invalid || review.preview.plan.blockers.length) return;
    const attempt = { ...review, approveKey: review.approveKey ?? key() };
    void perform("正在记录审批…", async () => {
      setSelected(attempt);
      const approved = await api.approveManagedPlan(project, review.preview, attempt.approveKey);
      setSelected({ ...attempt, approval: approved });
      refresh();
    }, attempt);
  }

  function startRun() {
    if (!review || !approval || review.invalid || approval.status !== "approved" ||
        (Date.parse(approval.expires_at) <= Date.now() && !review.startUnconfirmed)) return;
    const attempt = { ...review, startKey: review.startKey ?? key() };
    void perform("正在请求启动…", async () => {
      setSelected(attempt);
      const started = await api.startManagedRun(approval, attempt.startKey);
      setSelected(null);
      refresh();
      onOpenRun(started.run_id);
    }, attempt);
  }

  function readApproval(id: string) {
    if (!project || review?.startUnconfirmed) return;
    void perform("正在读取审批…", async () => {
      setSelected(null);
      const saved = await api.managedApproval(project, id);
      setSelected({ preview: saved, approval: saved });
    });
  }

  return <Panel title="受管 M1a">
    {!project ? <Notice>{availability}</Notice> : <>
      <p>此入口由 Core 单独启用。项目目录、分析单元和运行配置由本地启动参数固定。</p>
      <dl className="facts">
        <dt>受管项目</dt><dd><code>{project.root}</code></dd>
        <dt>分析单元</dt><dd><code>{project.unit_id}</code></dd>
      </dl>
      <button type="button" onClick={previewPlan} disabled={!!busy || review?.startUnconfirmed}>
        {review ? "重新预览 M1a 计划" : "预览 M1a 计划"}
      </button>
      {busy && <Notice>{busy}</Notice>}
      {message && <Notice>{message}</Notice>}
      {review && <>
        <ExactPlan preview={review.preview} />
        {!approval && <>
          <p>批准只为当前计划记录一张审批票据。启动需要下一步单独确认。</p>
          <button type="button" onClick={approvePlan}
            disabled={!!busy || !!review.invalid || !!review.preview.plan.blockers.length}>
            {review.approveKey && !review.invalid ? "重试批准此计划" : "批准此计划"}
          </button>
        </>}
        {approval && <>
          <dl className="facts">
            <dt>审批 Run</dt><dd><code>{approval.run_id}</code></dd>
            <dt>有效期至</dt><dd><time dateTime={approval.expires_at}>{approval.expires_at}</time></dd>
          </dl>
          {approval.status === "consumed" || review.invalid === "approval_consumed" ? <>
            <Notice>此审批已用于启动。</Notice>
            <button type="button" onClick={() => onOpenRun(approval.run_id)}>查看已启动 Run</button>
          </> : <>
            <Notice>{review.invalid || approval.status === "stale" || expired
              ? review.startUnconfirmed ? "审批已过期。可重试原请求，查询是否已启动。" : "审批已失效。请重新预览并审批。"
              : "计划已批准。启动后由 Core 执行上面列出的操作。"}</Notice>
            <button type="button" className="primary" onClick={startRun}
              disabled={!!busy || !!review.invalid || approval.status !== "approved" || (expired && !review.startUnconfirmed)}>
              {review.startKey ? "重试启动请求" : "启动已批准的 M1a Run"}
            </button>
          </>}
        </>}
      </>}
      <h3>待启动的审批</h3>
      <button type="button" onClick={refresh} disabled={approvals.loading}>刷新审批列表</button>
      {approvals.loading ? <Notice>正在读取审批列表…</Notice>
        : approvals.message ? <Notice>{approvals.message}</Notice>
        : approvals.data?.length ? <ul>{approvals.data.filter((ticket) => ticket.plan.root === project.root)
          .map((ticket) => <li key={ticket.run_id}>
            <code>{ticket.run_id}</code> · <time dateTime={ticket.expires_at}>{ticket.expires_at}</time>{" "}
            <button type="button" onClick={() => readApproval(ticket.run_id)}
              disabled={!!busy || review?.startUnconfirmed || ticket.run_id === approval?.run_id}>查看审批计划</button>
          </li>)}</ul> : <p>暂无待启动的审批。</p>}
    </>}
  </Panel>;
}
