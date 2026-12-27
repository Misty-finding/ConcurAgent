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
  return <details className="detail-group"><summary>查看计划详情</summary>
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
  </details>;
}

export function ManagedWorkflowPanel({ project, availability, active, hasRun, onNewPlan, onOpenRun }: {
  project: ManagedProject | null; availability: string; active: boolean; hasRun: boolean;
  onNewPlan: () => void; onOpenRun: (id: string) => void;
}) {
  const [selected, setSelected] = useState<Review | null>(null);
  const [busy, setBusy] = useState("");
  const [message, setMessage] = useState("");
  const [showApprovals, setShowApprovals] = useState(false);
  const [revision, setRevision] = useState(0);
  const [, updateClock] = useState(0);
  const pending = useRef(false);
  const review = project && selected?.preview.plan.root === project.root ? selected : null;
  const approval = review?.approval;
  const expiry = approval ? Date.parse(approval.expires_at) : 0;
  const expired = !!approval && expiry <= Date.now();
  const load = useCallback((signal: AbortSignal) => active && showApprovals && project
    ? api.managedApprovals(project, signal) : Promise.resolve([]), [active, showApprovals, project]);
  const approvals = useLoad(load, String(revision));
  const refresh = () => setRevision((value) => value + 1);

  useEffect(() => {
    if (!expiry) return;
    const timer = window.setTimeout(() => updateClock((value) => value + 1), Math.max(0, expiry - Date.now()));
    return () => window.clearTimeout(timer);
  }, [expiry]);

  async function perform(label: string, action: () => Promise<void>, getAttempt?: () => Review) {
    if (!active || !project || pending.current) return;
    pending.current = true;
    setBusy(label);
    setMessage("");
    try {
      await action();
    } catch (error) {
      const attempt = getAttempt?.();
      const code = error instanceof BffError ? error.code : "";
      const terminal = !!attempt && rejected.has(code);
      const uncertain = !!attempt?.startKey && (!(error instanceof BffError) || error.status >= 500);
      if (attempt) setSelected({ ...attempt, invalid: terminal ? code : undefined,
        startUnconfirmed: !terminal && (attempt.startUnconfirmed || uncertain) });
      if (terminal) refresh();
      setMessage(`${errorText(error)}${code === "approval_consumed" ? "。此审批已用于启动。"
        : terminal ? "。此计划或审批已失效，请重新检查计划。"
        : code === "run_busy" ? "。已有运行或本地实验室正在使用中，请稍后重试。"
        : code === "workflow_lab_unsettled" ? "。上次试验的清理还未确认，请核对运行记录。"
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
      onNewPlan();
      setSelected(null);
      setSelected({ preview: await api.managedPlan(project) });
    });
  }

  function confirmRun() {
    if (!project || !review || review.invalid || review.preview.plan.blockers.length ||
        (approval && (approval.status !== "approved" || (expired && !review.startUnconfirmed)))) return;
    let attempt = review;
    void perform(approval ? "正在启动分析…" : "正在记录确认…", async () => {
      let ticket = attempt.approval;
      if (!ticket) {
        const approveKey = attempt.approveKey ?? key();
        attempt = { ...attempt, approveKey };
        setSelected(attempt);
        ticket = await api.approveManagedPlan(project, attempt.preview, approveKey);
        attempt = { ...attempt, approval: ticket };
        setSelected(attempt);
        refresh();
        if (ticket.status !== "approved" || Date.parse(ticket.expires_at) <= Date.now()) return;
      }
      const startKey = attempt.startKey ?? key();
      attempt = { ...attempt, startKey };
      setSelected(attempt);
      setBusy("正在启动分析…");
      const started = await api.startManagedRun(ticket, startKey);
      setSelected(null);
      refresh();
      onOpenRun(started.run_id);
    }, () => attempt);
  }

  function readApproval(id: string) {
    if (!project || review?.startUnconfirmed) return;
    void perform("正在读取审批…", async () => {
      onNewPlan();
      setSelected(null);
      const saved = await api.managedApproval(project, id);
      setSelected({ preview: saved, approval: saved });
    });
  }

  if (hasRun) return project ? <div className="toolbar new-analysis">
    <button type="button" onClick={previewPlan} disabled={!!busy}>开始新的分析</button>
  </div> : null;

  const consumed = approval && (approval.status === "consumed" || review?.invalid === "approval_consumed");
  const stale = approval && (approval.status === "stale" || (expired && !review?.startUnconfirmed));
  return <Panel title={review ? "确认本次分析" : "新建分析"}>
    {!project ? <Notice>{availability}</Notice> : <>
      <p>拼团锁单 · 对照串行与并行的重复请求，核对业务结果。</p>
      <p className="project-target"><code>{project.unit_id}</code> <span>{project.root}</span></p>
      {!review && <button className="primary" type="button" onClick={previewPlan} disabled={!!busy}>开始分析</button>}
      {busy && <Notice>{busy}</Notice>}
      {message && <Notice>{message}</Notice>}
      {review && <>
        <dl className="facts">
          <dt>测试入口</dt><dd><code>{review.preview.plan.scenario.entry}</code></dd>
          <dt>执行影响</dt><dd>在独立副本构建和插桩，在专用实验室准备测试数据、启动测试应用，运行串行与并行两轮试验后清理试验资源。</dd>
        </dl>
        <ExactPlan preview={review.preview} />
        {!!review.preview.plan.blockers.length && <Notice>计划有阻塞项，暂时不能启动：<code>{review.preview.plan.blockers.join(" · ")}</code></Notice>}
        {stale && <Notice>审批已失效。请重新检查计划。</Notice>}
        {expired && review.startUnconfirmed && <Notice>审批已过期。可重试原请求，查询是否已启动。</Notice>}
        <div className="toolbar analysis-actions">
          {consumed ? <button type="button" onClick={() => onOpenRun(approval.run_id)}>查看已启动 Run</button>
            : <button type="button" className="primary" onClick={confirmRun}
                disabled={!!busy || !!review.invalid || !!stale || !!review.preview.plan.blockers.length}>
                {review.startKey ? "重试启动请求" : review.approveKey && !approval ? "重试确认" : "确认并启动"}
              </button>}
          <button type="button" onClick={previewPlan} disabled={!!busy || review.startUnconfirmed}>重新检查计划</button>
        </div>
      </>}
      <details className="detail-group" onToggle={(event) => setShowApprovals(event.currentTarget.open)}>
        <summary>查看待启动的审批</summary>
        {showApprovals && <>
          <button type="button" onClick={refresh} disabled={approvals.loading}>刷新审批列表</button>
          {approvals.loading ? <Notice>正在读取审批列表…</Notice>
            : approvals.message ? <Notice>{approvals.message}</Notice>
            : approvals.data?.length ? <ul>{approvals.data.filter((ticket) => ticket.plan.root === project.root).map((ticket) => <li key={ticket.run_id}>
              <code>{ticket.run_id}</code> · <time dateTime={ticket.expires_at}>{ticket.expires_at}</time>{" "}
              <button type="button" onClick={() => readApproval(ticket.run_id)}
                disabled={!!busy || review?.startUnconfirmed || ticket.run_id === approval?.run_id}>查看审批计划</button>
            </li>)}</ul> : <p>暂无待启动的审批。</p>}
        </>}
      </details>
    </>}
  </Panel>;
}
