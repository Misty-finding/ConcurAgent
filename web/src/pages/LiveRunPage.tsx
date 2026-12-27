import { useRef, useState } from "react";
import type { FormEvent } from "react";
import { api, BffError, errorText } from "../api";
import type { ApprovalDecision, Mode, Run } from "../api";
import { M1aTimeline } from "../components/M1aTimeline";
import type { useRunEvents } from "../hooks";
import { Notice, Panel, Status } from "../ui";

const phases = {
  idle: "等待 Run", connecting: "正在连接", connected: "正在接收",
  waiting: "本批结束 · 等待续读", interrupted: "连接中断 · 正在重试",
};
const actions = { pause: "请求暂停", resume: "请求恢复", cancel: "取消并请求清理", reconcile: "协调恢复" };
type Action = keyof typeof actions;
export type ControlKeys = Partial<Record<Action, string>>;
const actionNames = Object.keys(actions) as Action[];

export function LiveRunPage({ mode, run, stream, refresh, keys }: {
  mode: Mode; run: Run; stream: ReturnType<typeof useRunEvents>; refresh: () => void; keys: ControlKeys;
}) {
  const control = mode === "control";
  const [active, setActive] = useState<Action | null>(null);
  const [feedback, setFeedback] = useState("");
  const [outcomes, setOutcomes] = useState<Partial<Record<Action, string>>>({});
  const pending = useRef(false);

  async function dispatch(action: Action) {
    if (!control || pending.current || outcomes[action]) return;
    if (action === "cancel" && !keys.cancel &&
        !window.confirm(`取消 Run ${run.run_id} 并请求清理？`)) return;
    pending.current = true;
    setActive(action);
    setFeedback("");
    const key = keys[action] ??= action === "cancel" ? `web:cancel:${run.run_id}` : crypto.randomUUID();
    try {
      let outcome: string;
      if (action === "pause" || action === "resume") {
        const receipt = await api[action](run.run_id, key);
        outcome = receipt.idempotent_replay ? "已有相同请求回执" : "请求已记录，等待 Run 状态更新";
        const opposite = action === "pause" ? "resume" : "pause";
        delete keys[opposite];
        setOutcomes((previous) => ({ ...previous, [opposite]: undefined }));
      } else if (action === "cancel") {
        const receipt = await api.cancel(run.run_id, key);
        outcome = `取消回执 · ${receipt.cleanup_state}`;
      } else {
        const receipt = await api.reconcile(run.run_id, key);
        outcome = `已协调 ${receipt.recovered_ops.length} 项，仍未知 ${receipt.unknown_ops.length} 项`;
        if (receipt.cleanup_results.length) outcome += ` · 清理：${receipt.cleanup_results.map((item) => item.state).join(" / ")}`;
      }
      setOutcomes((previous) => ({ ...previous, [action]: outcome }));
      refresh();
    } catch (error) {
      setFeedback(`${actions[action]}：${errorText(error)}`);
    } finally {
      pending.current = false;
      setActive(null);
    }
  }

  return <div className="page-stack">
    <M1aTimeline run={run} events={stream.events} gap={stream.gap} />
    <Panel title="工作流事件">
      <div className="toolbar"><span className="badge info">{phases[stream.phase]}</span>
        <span>续读游标 <code>after_seq={stream.cursor}</code></span>
        {stream.cancelEvent && <span>取消清理回执 <Status value={stream.cancelEvent.status} /></span>}
      </div>
      {stream.gap && <Notice>已接收事件的序号存在缺口，请重新打开 Run 核对持久化记录。</Notice>}
      {stream.events.length > 0 ? <>
        <p>显示最近 {stream.events.length} 条已提交事件，上限 200 条。</p>
        <div className="table-scroll event-table"><table>
          <thead><tr><th>seq</th><th>时间</th><th>阶段 / 任务</th><th>事件</th><th>状态</th><th>耗时</th><th>引用与指标</th></tr></thead>
          <tbody>{[...stream.events].reverse().map((event) => <tr key={event.seq}>
            <td><code>{event.seq}</code></td><td><code>{event.ts}</code></td>
            <td>{event.stage}{event.task_id && <> / <code>{event.task_id}</code></>}</td>
            <td><code>{event.type}</code></td><td><Status value={event.status} /></td>
            <td>{event.elapsed_ms > 0 ? `${event.elapsed_ms} ms` : "—"}</td>
            <td>{event.refs !== "{}" && <details><summary>查看</summary><pre>{event.refs}</pre></details>}</td>
          </tr>)}</tbody>
        </table></div>
      </> : <p>尚未接收到已提交事件。</p>}
    </Panel>
    <Panel title="Run 控制">
      <p>{control ? "暂停与恢复记录操作请求；实际状态以持久化 Run 和事件为准。失败后重试会沿用请求键。"
        : "当前为 read_only，控制操作不可用。"}</p>
      <div className="toolbar">{actionNames.map((action) => <button type="button" key={action}
        disabled={!control || active !== null || !!outcomes[action]} onClick={() => void dispatch(action)}>
        {active === action ? "提交中…" : actions[action]}</button>)}</div>
      {actionNames.map((action) => outcomes[action] && <p key={action}>{actions[action]} · <code>{outcomes[action]}</code></p>)}
      {control && outcomes.reconcile && <button type="button" disabled={active !== null} onClick={() => {
        delete keys.reconcile;
        setOutcomes((previous) => ({ ...previous, reconcile: undefined }));
      }}>准备新的协调请求</button>}
      {feedback && <Notice>{feedback}</Notice>}
    </Panel>
    <ApprovalForm enabled={control} runId={run.run_id} refresh={refresh} />
  </div>;
}

function ApprovalForm({ enabled, runId, refresh }: { enabled: boolean; runId: string; refresh: () => void }) {
  const [hash, setHash] = useState("");
  const [plan, setPlan] = useState("");
  const [action, setAction] = useState("");
  const [decision, setDecision] = useState<ApprovalDecision["decision"]>("approve");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [handled, setHandled] = useState("");
  const pending = useRef(false);
  const ticket = JSON.stringify([hash.trim(), plan.trim(), action.trim()]);
  const valid = !!(hash.trim() && plan.trim() && action.trim() && ticket !== handled);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!enabled || !valid || pending.current) return;
    pending.current = true;
    setBusy(true);
    setMessage("");
    try {
      const result = await api.approval(runId, hash.trim(), { decision, plan_ref: plan.trim(), action_hash: action.trim() });
      setHandled(ticket);
      setMessage(`BFF 审批回执：${result.status}。`);
      refresh();
    } catch (error) {
      if (error instanceof BffError && error.status === 409 && error.code !== "stale_owner_epoch") {
        setHandled(ticket);
        setMessage("409 · 审批票据已过期、已处理或不匹配。请向 Core 获取当前票据后再提交。");
      } else {
        setMessage(errorText(error));
      }
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  return <Panel title="审批票据">
    <p>当前 BFF 没有待审批列表。请从 Core 取得该 Run 的票据及计划、动作引用；仅 control 模式可提交。</p>
    <form onSubmit={submit}>
      <fieldset className="form-grid" disabled={!enabled || busy}>
        <div className="grid-three">
          <label>审批哈希<input className="mono" value={hash} required autoComplete="off" onChange={(e) => setHash(e.target.value)} /></label>
          <label>计划引用<input className="mono" value={plan} required autoComplete="off" onChange={(e) => setPlan(e.target.value)} /></label>
          <label>动作哈希<input className="mono" value={action} required autoComplete="off" onChange={(e) => setAction(e.target.value)} /></label>
        </div>
        <label>决定<select value={decision} onChange={(e) => setDecision(e.target.value === "reject" ? "reject" : "approve")}>
          <option value="approve">批准</option><option value="reject">拒绝</option>
        </select></label>
        <div><button className="approval" disabled={!valid}>{busy ? "提交中…" : "提交审批"}</button></div>
      </fieldset>
    </form>
    {message && <Notice>{message}</Notice>}
  </Panel>;
}
