import { useCallback, useState } from "react";
import type { ReactNode } from "react";
import { api, BffError, runKinds, runListStatuses } from "../api";
import type { RunFilters } from "../api";
import { useLoad } from "../hooks";
import { Notice, runProgressLabel } from "../ui";

export function RunPicker({ connected, probing, onOpen, children }: {
  connected: boolean; probing: boolean; onOpen: (id: string) => void; children: ReactNode;
}) {
  return <section className="panel" aria-label="运行历史">
    {connected ? <ScopedRunList onOpen={onOpen}>{children}</ScopedRunList>
      : <Notice>{probing ? "正在检查连接…" : "连接本机服务后可浏览历史报告。"}</Notice>}
  </section>;
}

function ScopedRunList({ onOpen, children }: { onOpen: (id: string) => void; children: ReactNode }) {
  const [filters, setFilters] = useState<RunFilters>({});
  const load = useCallback(async (signal: AbortSignal) => ({
    filters, page: await api.runs(filters, signal),
  }), [filters]);
  const result = useLoad(load);
  const page = result.data?.filters === filters ? result.data.page : undefined;
  const nextBefore = page?.next_before ?? null;
  const unavailable = result.error instanceof BffError && result.error.status === 404;

  function refresh() {
    setFilters((current) => ({ ...current, before: undefined }));
  }

  return <>
    <div className="toolbar history-toolbar">
      <span>当前项目的运行记录</span>
      <button type="button" disabled={result.loading} onClick={refresh}>刷新列表</button>
    </div>
    <details className="detail-group">
      <summary>筛选或按 Run ID 查找</summary>
      <p>筛选使用已保存的记录状态，实际进度请打开记录查看。</p>
      <div className="run-picker">
        {!unavailable && <>
          <label>记录状态<select value={filters.status ?? ""} onChange={(event) => {
            const status = runListStatuses.find((value) => value === event.target.value);
            setFilters((current) => ({ ...current, before: undefined, status }));
          }}>
            <option value="">全部状态</option>
            {runListStatuses.map((status) => <option key={status} value={status}>{runProgressLabel(status, status)}</option>)}
          </select></label>
          <label>Run 类型<select value={filters.kind ?? ""} onChange={(event) => {
            const kind = runKinds.find((value) => value === event.target.value);
            setFilters((current) => ({ ...current, before: undefined, kind }));
          }}>
            <option value="">全部类型</option>
            {runKinds.map((kind) => <option key={kind}>{kind}</option>)}
          </select></label>
        </>}
      </div>
      {children}
    </details>
    <div aria-busy={result.loading}>
      {result.error ? <Notice>{unavailable
        ? "此 BFF 未提供当前根目录的 Run 列表。仍可手动输入 Run ID。"
        : `无法读取 Run 列表：${result.message}`}</Notice> : !page
        ? <Notice>正在读取 Run 列表…</Notice> : page.runs.length === 0
        ? <p>{filters.status || filters.kind ? "没有符合筛选条件的运行。" : "当前项目还没有运行记录。"}</p>
        : <div className="table-scroll"><table>
          <thead><tr><th>Run ID</th><th>状态</th><th>创建时间</th><th>操作</th></tr></thead>
          <tbody>{page.runs.map((run) => <tr key={run.run_id}>
            <td><code>{run.run_id}</code></td>
            <td>{runProgressLabel(run.status, run.kind === "legacy" ? null : run.workflow_status)}</td>
            <td><time dateTime={run.created_at}>{run.created_at}</time></td>
            <td><button type="button" aria-label={`打开 Run ${run.run_id}`}
              onClick={() => onOpen(run.run_id)}>查看结果</button></td>
          </tr>)}</tbody>
        </table></div>}
    </div>
    {nextBefore !== null && <button type="button" onClick={() =>
      setFilters((current) => ({ ...current, before: nextBefore }))}>较旧一页</button>}
  </>;
}
