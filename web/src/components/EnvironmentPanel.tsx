import { useCallback, useState } from "react";
import { api, BffError } from "../api";
import { useLoad } from "../hooks";
import { Notice, Panel, Status } from "../ui";

type Snapshot = Awaited<ReturnType<typeof api.environment>>;
type Receipt = Snapshot["environment_bootstrap"][number];

const stateText: Record<Receipt["state"], string> = {
  pending: "等待执行，结果尚未确认。",
  running: "回执记录为执行中，结果尚未确认。",
  done: "历史已确认：回执记录操作已完成。",
  failed: "回执记录操作失败。",
  unknown: "结果未知，无法确认操作是否完成。",
  cleanup_pending: "待清理，尚未确认完成。",
};
const operationId = /^[0-9a-f]{32}$/;
const sha256 = /^[0-9a-f]{64}$/;

function Reference({ value, format }: { value: string | null; format: RegExp }) {
  if (value === null) return "未记录";
  return format.test(value) ? <code>{value}</code> : "引用格式不受支持";
}

function ReceiptGroup({ title, receipts }: { title: string; receipts: Receipt[] }) {
  return <>
    <h3>{title}</h3>
    {receipts.length ? <div className="table-scroll"><table aria-label={title}>
      <thead><tr><th scope="col">操作 ID</th><th scope="col">回执状态</th>
        <th scope="col">输入摘要（SHA-256）</th><th scope="col">结果证据引用</th></tr></thead>
      <tbody>{receipts.map((receipt) => <tr key={receipt.op_id}>
        <td><Reference value={receipt.op_id} format={operationId} /></td>
        <td>{Object.hasOwn(stateText, receipt.state) ? <>
          <Status value={receipt.state} /> {stateText[receipt.state]}
        </> : "无法识别回执状态。"}</td>
        <td><Reference value={receipt.input_hash} format={sha256} /></td>
        <td><Reference value={receipt.result_ref} format={sha256} /></td>
      </tr>)}</tbody>
    </table></div> : <p>暂无已保存的{title}。</p>}
  </>;
}

export function EnvironmentReceipts({ snapshot }: { snapshot: Snapshot }) {
  return <>
    <ReceiptGroup title="环境准备与验证回执" receipts={snapshot.environment_bootstrap} />
    <ReceiptGroup title="清理回执" receipts={snapshot.cleanup} />
  </>;
}

function RunEnvironment({ runId }: { runId: string }) {
  const [reload, setReload] = useState(0);
  const refresh = () => setReload((current) => current + 1);
  const load = useCallback(async (signal: AbortSignal) => {
    const snapshot = await api.environment(runId, signal);
    if (snapshot?.run_id !== runId || !Array.isArray(snapshot.environment_bootstrap) ||
        !Array.isArray(snapshot.cleanup)) throw new BffError(502);
    return snapshot;
  }, [runId]);
  const { data, loading, message } = useLoad(load, String(reload));

  return <>
    <button type="button" disabled={loading} onClick={refresh}>刷新回执</button>
    {loading ? <p role="status">正在读取已保存的环境与清理回执…</p>
      : message ? <Notice>无法读取环境与清理回执。{message}</Notice>
      : data && <EnvironmentReceipts snapshot={data} />}
  </>;
}

export function EnvironmentPanel({ runId, connected }: { runId: string; connected: boolean }) {
  return <Panel title="环境（Environment）">
    <p>此处只读取已保存的操作回执。回执记录的是操作结果；当前拓扑、健康和隔离状态无法由这些回执判断。</p>
    {!connected ? <p>离线预览：连接本地服务后可读取回执。</p>
      : !runId ? <p>打开已有 Run 后可读取回执。</p>
      : <RunEnvironment key={runId} runId={runId} />}
  </Panel>;
}
