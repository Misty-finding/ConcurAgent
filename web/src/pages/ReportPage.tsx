import { useCallback, useRef, useState } from "react";
import type { FormEvent } from "react";
import { api, BffError, errorText } from "../api";
import type { Evidence, Mode } from "../api";
import type { ArtifactRef, Candidate, ReviewConclusion, WorkflowEventEnvelope, WorkflowReport } from "../generated/workflow";
import { parseRefs, useLoad } from "../hooks";
import { renderWorkflowReport } from "../reportRendering";
import type { WorkflowReportFormat } from "../reportRendering";
import { Notice, Panel, Status } from "../ui";

const shaPattern = /^[0-9a-f]{64}$/;
const verdictLabels: Record<string, string> = {
  confirmed: "已确认问题", not_reproduced: "本次未复现", inconclusive: "无法下结论",
  partial: "结果不完整", blocked: "试验受阻", blocked_needs_evidence: "缺少执行证据",
};

function downloadReport(report: WorkflowReport, format: WorkflowReportFormat) {
  const html = format === "html";
  const blob = new Blob([renderWorkflowReport(report, format)], {
    type: html ? "text/html;charset=utf-8" : "text/markdown;charset=utf-8",
  });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = html ? "workflow-report.html" : "workflow-report.md";
  document.body.append(link);
  try {
    link.click();
  } finally {
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1_000);
  }
}

function manifestEntries(raw: string, runId: string): ArtifactRef[] {
  const data: unknown = JSON.parse(raw);
  if (!data || typeof data !== "object" || !("run_id" in data) || data.run_id !== runId ||
      !("entries" in data) || !Array.isArray(data.entries)) throw new Error("invalid manifest");
  return (data.entries as unknown[]).filter((entry): entry is ArtifactRef => !!entry && typeof entry === "object" &&
    "ref" in entry && typeof entry.ref === "string" && "path" in entry && typeof entry.path === "string" &&
    "sha256" in entry && typeof entry.sha256 === "string" && shaPattern.test(entry.sha256));
}

export function ReportPage({ mode, runId, finished, reportEvent }: {
  mode: Mode; runId: string; finished: boolean; reportEvent?: WorkflowEventEnvelope;
}) {
  const [reload, setReload] = useState(0);
  const [shaInput, setShaInput] = useState("");
  const [selection, setSelection] = useState({ sha: "", attempt: 0 });
  const [readSources, setReadSources] = useState<Set<string>>(new Set());
  const seq = reportEvent?.seq;
  const manifest = reportEvent ? parseRefs(reportEvent.refs).manifest : null;
  const manifestSha = typeof manifest === "string" && shaPattern.test(manifest) ? manifest : null;

  const refreshKey = `${reload}:${seq ?? 0}`;
  const reportResult = useLoad(useCallback((signal: AbortSignal) => api.report(runId, signal), [runId]), refreshKey);
  const environment = useLoad(useCallback((signal: AbortSignal) => api.environment(runId, signal), [runId]), refreshKey);
  const index = useLoad(useCallback(async (signal: AbortSignal): Promise<ArtifactRef[]> => {
    if (!manifestSha) return [];
    return manifestEntries(await api.artifact(runId, manifestSha, signal), runId);
  }, [runId, manifestSha]), refreshKey);
  const evidence = useLoad(useCallback(async (signal: AbortSignal): Promise<Evidence | null> => {
    const { sha } = selection;
    if (!sha) return null;
    if (mode === "control") return api.evidence(runId, sha, signal);
    const text = await api.artifact(runId, sha, signal);
    return { sha256: sha, ref: sha, run_id: runId, size_bytes: new TextEncoder().encode(text).length, text };
  }, [mode, runId, selection]));

  const report = reportResult.data;
  const gaps = [...new Set(report?.gaps ?? [])];
  const artifacts = new Map<string, ArtifactRef>();
  for (const entry of [
    ...(index.data ?? []), ...(report?.trials ?? []).flatMap((item) => item.artifact_refs ?? []),
    ...(report?.candidates ?? []).flatMap((item) => [...(item.source_refs ?? []), ...(item.evidence_refs ?? [])]),
    ...(report?.reviews ?? []).flatMap((item) => item.source_refs ?? []),
    ...(report?.units ?? []).flatMap((unit) => (unit.module_inventory ?? []).flatMap((item) => item.source_ref ?? [])),
  ]) {
    if (!artifacts.has(entry.sha256)) artifacts.set(entry.sha256, entry);
  }
  const showEvidence = (sha: string) => {
    setShaInput(sha);
    setSelection((previous) => ({ sha, attempt: previous.attempt + 1 }));
  };
  const viewed = !evidence.loading && evidence.data?.sha256 === selection.sha ? evidence.data : null;

  return <div className="page-stack">
    <Panel title="分析结果">
      {reportResult.error ? <Notice>{reportResult.error instanceof BffError && reportResult.error.code === "report_not_found"
        ? (finished ? "此运行没有已保存的报告，可在运行详情中查看原因。" : "报告尚未生成。生成后会在这里显示。")
        : reportResult.message}</Notice> : !report ? <p>正在读取报告…</p> : <>
        <p className="result-verdict"><strong>{verdictLabels[report.verdict] ?? report.verdict}</strong> <Status value={report.verdict} /></p>
        <div role="group" aria-label="下载持久化报告">
          <button type="button" disabled={reportResult.loading} onClick={() => downloadReport(report, "markdown")}>下载 Markdown</button>
          <button type="button" disabled={reportResult.loading} onClick={() => downloadReport(report, "html")}>下载 HTML</button>
        </div>
        {gaps.length > 0 && <><h3>证据缺口</h3><ul>{gaps.map((gap) => <li key={gap}>{gap}</li>)}</ul></>}
      </>}
      <details className="detail-group">
        <summary>查看报告详情与回执</summary>
        <button type="button" disabled={reportResult.loading} onClick={() => setReload((value) => value + 1)}>刷新报告与回执</button>
        {report && <>
          <dl className="facts">
            <dt>清理状态（报告）</dt><dd><Status value={report.cleanup_state} /></dd>
            <dt>快照 SHA</dt><dd><code>{report.snapshot_sha256}</code></dd>
            <dt>预算</dt><dd><code>{report.budget_summary.profile_id}</code> · {report.budget_summary.requests_used} / {report.budget_summary.max_requests} 次 · {report.budget_summary.tokens_used} / {report.budget_summary.max_tokens} Token</dd>
          </dl>
          {report.java8_runtime_evidence === false && <Notice><code>java8_runtime_evidence=false</code> · 此报告不提供 Java 8 运行时证据；目标字节码为 Java 8 不等于在 JDK 8 上验证过。</Notice>}
          {(report.trials?.length ?? 0) > 0 && <div className="table-scroll"><table>
            <thead><tr><th>试验</th><th>模式</th><th>Seed</th><th>状态</th><th>断言</th></tr></thead>
            <tbody>{report.trials?.map((trial) => <tr key={trial.trial_id}><td><code>{trial.trial_id}</code></td>
              <td>{trial.mode}</td><td><code>{trial.seed}</code></td><td><Status value={trial.status} /></td>
              <td>{trial.assertions_passed ? "通过" : "未通过"}</td></tr>)}</tbody>
          </table></div>}
        </>}
        <h3>持久化环境与清理回执</h3>
        {environment.message ? <Notice>{environment.message}</Notice> : environment.data ? <>
          {[...environment.data.environment_bootstrap, ...environment.data.cleanup].length > 0
            ? <ul>{[...environment.data.environment_bootstrap, ...environment.data.cleanup].map((op) =>
              <li key={op.op_id}>{op.kind} · <code>{op.op_id}</code> <Status value={op.state} /></li>)}</ul>
            : <p>暂无环境或清理回执。</p>}
        </> : <p>正在读取回执…</p>}
      </details>
    </Panel>
    <details className="panel detail-group">
      <summary>查看证据与工件</summary>
      {manifestSha && <p>清单 SHA <code>{manifestSha}</code> <button type="button" onClick={() => showEvidence(manifestSha)}>查看清单</button></p>}
      {index.message && <Notice>无法读取工件清单：{index.message}</Notice>}
      {artifacts.size ? <div className="table-scroll"><table>
        <thead><tr><th>引用</th><th>SHA-256</th><th>路径</th><th>证据</th></tr></thead>
        <tbody>{[...artifacts.values()].map((entry) => <tr key={entry.sha256}>
          <td>{entry.ref}</td><td><code>{entry.sha256}</code></td><td><code>{entry.path}</code></td>
          <td><button type="button" onClick={() => showEvidence(entry.sha256)}>查看</button></td>
        </tr>)}</tbody>
      </table></div> : <p>{index.loading && manifestSha ? "正在读取工件清单…" : "暂无可列出的工件引用。"}</p>}
      <form className="inline-form" onSubmit={(event) => {
        event.preventDefault();
        if (shaPattern.test(shaInput.trim())) showEvidence(shaInput.trim());
      }}>
        <label>Run 工件 SHA-256<input className="mono" value={shaInput} maxLength={64} autoComplete="off"
          onChange={(event) => setShaInput(event.target.value)} /></label>
        <button disabled={!shaPattern.test(shaInput.trim())}>打开证据</button>
      </form>
      {selection.sha && (evidence.loading || (!viewed && !evidence.error)) && <p>正在读取证据…</p>}
      {evidence.message && <Notice>{evidence.message} · 仅可查看属于此 Run 的可读文本工件。</Notice>}
      {viewed && <div className="inset">
        <p><code>{viewed.sha256}</code> · {viewed.size_bytes} 字节</p>
        <pre className="evidence-text">{viewed.text}</pre>
        {mode === "control" && <button type="button" disabled={readSources.has(viewed.sha256)} onClick={() => setReadSources((previous) =>
          new Set(previous).add(viewed.sha256))}>{readSources.has(viewed.sha256) ? "已标记重读" : "标记已重读"}</button>}
      </div>}
      {(mode === "control" || !!report?.candidates?.length || !!report?.reviews?.length) && <>
        <h3>候选与独立复核</h3>
        {report?.candidates?.map((candidate) => <p key={candidate.candidate_id}>
          <code>{candidate.candidate_id}</code> · {candidate.claim}</p>)}
        {report?.reviews?.map((review) => <p key={review.review_id}>
          <code>{review.candidate_id}</code> · <Status value={review.verdict} /> {review.rationale}</p>)}
        {mode === "control" && (report?.candidates?.length ? <ReviewForm enabled runId={runId}
          candidates={report.candidates} readSources={readSources} showEvidence={showEvidence} /> : <p>暂无候选可复核。</p>)}
      </>}
    </details>
  </div>;
}

function ReviewForm({ enabled, runId, candidates, readSources, showEvidence }: {
  enabled: boolean; runId: string; candidates: Candidate[]; readSources: Set<string>;
  showEvidence: (sha: string) => void;
}) {
  const [candidateId, setCandidateId] = useState("");
  const [reviewSession, setReviewSession] = useState("");
  const [verdict, setVerdict] = useState<ReviewConclusion["verdict"]>("evidence_insufficient");
  const [rationale, setRationale] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [receipt, setReceipt] = useState("");
  const [error, setError] = useState("");
  const pending = useRef(false);
  const request = useRef<{ signature: string; key: string; reviewId: string } | null>(null);
  const candidate = candidates.find((item) => item.candidate_id === candidateId) ?? candidates[0];
  const sources = (candidate.source_refs ?? []).filter((source) => readSources.has(source.sha256) && selected.includes(source.sha256));
  const valid = !!(reviewSession.trim() && rationale.trim() && (verdict === "evidence_insufficient" || sources.length));

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!enabled || !valid || pending.current || receipt) return;
    const draft: Omit<ReviewConclusion, "review_id"> = { schema_version: 1, candidate_id: candidate.candidate_id,
      review_session: reviewSession.trim(), verdict, rationale: rationale.trim(), source_refs: sources };
    const signature = JSON.stringify(draft);
    if (request.current?.signature !== signature) request.current = { signature, key: crypto.randomUUID(), reviewId: crypto.randomUUID() };
    pending.current = true;
    setBusy(true);
    setError("");
    try {
      const result = await api.review(runId, request.current.key, { ...draft, review_id: request.current.reviewId });
      setReceipt(result.idempotent_replay ? "该复核已有相同回执。" : "复核已记录为 Run 事件。此回执不修改已发布的报告。");
    } catch (failure) {
      setError(errorText(failure));
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  return <form onSubmit={submit}>
    <fieldset className="form-grid" disabled={!enabled || busy || !!receipt}>
      <div className="grid-three">
        <label>候选<select value={candidate.candidate_id} onChange={(event) => { setCandidateId(event.target.value); setSelected([]); }}>
          {candidates.map((item) => <option key={item.candidate_id}>{item.candidate_id}</option>)}
        </select></label>
        <label>独立复核会话 ID<input className="mono" value={reviewSession} required autoComplete="off"
          onChange={(event) => setReviewSession(event.target.value)} /></label>
        <label>结论<select value={verdict} onChange={(event) => setVerdict(event.target.value as ReviewConclusion["verdict"])}>
          <option value="evidence_insufficient">证据不足</option><option value="supported">支持</option><option value="excluded">排除</option>
        </select></label>
      </div>
      <label>依据<textarea value={rationale} required rows={3} onChange={(event) => setRationale(event.target.value)} /></label>
      <div>
        <p>支持或排除需要附上已重读的源码引用。</p>
        {candidate.source_refs?.map((source) => <label className="checkbox" key={source.sha256}>
          <input type="checkbox" disabled={!readSources.has(source.sha256)} checked={selected.includes(source.sha256)}
            onChange={(event) => setSelected(event.target.checked ? [...selected, source.sha256] : selected.filter((sha) => sha !== source.sha256))} />
          <code>{source.ref}</code><button type="button" onClick={() => showEvidence(source.sha256)}>打开源码</button>
        </label>)}
      </div>
      <div><button className="primary" disabled={!valid}>{busy ? "提交中…" : "提交独立复核"}</button></div>
    </fieldset>
    {error && <Notice>{error}</Notice>}
    {receipt && <><Notice>{receipt}</Notice><button type="button" disabled={!enabled} onClick={() => {
      request.current = null;
      setRationale(""); setSelected([]); setReviewSession(""); setReceipt("");
    }}>新建复核</button></>}
  </form>;
}
