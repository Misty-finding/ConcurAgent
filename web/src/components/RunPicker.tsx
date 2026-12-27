import { useCallback, useRef, useState } from "react";
import { api, BffError, runKinds, runListStatuses } from "../api";
import type { RunFilters } from "../api";
import { useLoad } from "../hooks";
import { Notice } from "../ui";

export function RunPicker({ connected, probing, selected, onOpen }: {
  connected: boolean; probing: boolean; selected: string; onOpen: (id: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const summary = useRef<HTMLElement>(null);

  function choose(id: string) {
    onOpen(id);
    setOpen(false);
    summary.current?.focus();
  }

  return <details className="panel" open={open} onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary ref={summary}>浏览 Run 列表</summary>
    {open && (connected ? <ScopedRunList selected={selected} onOpen={choose} />
      : <Notice>{probing ? "正在检查 BFF 会话…" : "离线预览无法读取 Run 列表。连接 BFF 后可浏览已有记录。"}</Notice>)}
  </details>;
}

function ScopedRunList({ selected, onOpen }: { selected: string; onOpen: (id: string) => void }) {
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
    <p>仅列出 BFF 为当前根目录提供的只读记录。筛选使用记录状态，不能据此确认 worker 正在执行。</p>
    <div className="run-picker">
      {!unavailable && <>
        <label>记录状态<select value={filters.status ?? ""} onChange={(event) => {
          const status = runListStatuses.find((value) => value === event.target.value);
          setFilters((current) => ({ ...current, before: undefined, status }));
        }}>
          <option value="">全部状态</option>
          {runListStatuses.map((status) => <option key={status}>{status}</option>)}
        </select></label>
        <label>Run 类型<select value={filters.kind ?? ""} onChange={(event) => {
          const kind = runKinds.find((value) => value === event.target.value);
          setFilters((current) => ({ ...current, before: undefined, kind }));
        }}>
          <option value="">全部类型</option>
          {runKinds.map((kind) => <option key={kind}>{kind}</option>)}
        </select></label>
      </>}
      <button type="button" disabled={result.loading} onClick={refresh}>刷新列表</button>
      {nextBefore !== null && <button type="button" onClick={() =>
        setFilters((current) => ({ ...current, before: nextBefore }))}>较旧一页</button>}
    </div>
    <div aria-busy={result.loading}>
      {result.error ? <Notice>{unavailable
        ? "此 BFF 未提供当前根目录的 Run 列表。仍可手动输入 Run ID。"
        : `无法读取 Run 列表：${result.message}`}</Notice> : !page
        ? <Notice>正在读取 Run 列表…</Notice> : page.runs.length === 0
        ? <Notice>{filters.status || filters.kind ? "没有符合筛选条件的 Run。" : "此范围暂无 Run。"}</Notice>
        : <div className="table-scroll"><table>
          <thead><tr><th>Run ID</th><th>类型</th><th>记录状态</th><th>快照状态</th><th>创建时间</th><th>操作</th></tr></thead>
          <tbody>{page.runs.map((run) => <tr key={run.run_id}>
            <td><code>{run.run_id}</code></td><td><code>{run.kind}</code></td><td><code>{run.status}</code></td>
            <td><code>{run.kind !== "legacy" && run.workflow_status ? run.workflow_status : "—"}</code></td>
            <td><time dateTime={run.created_at}>{run.created_at}</time></td>
            <td><button type="button" aria-label={`打开 Run ${run.run_id}`}
              aria-current={run.run_id === selected ? "true" : undefined}
              onClick={() => onOpen(run.run_id)}>{run.run_id === selected ? "当前 Run" : "打开"}</button></td>
          </tr>)}</tbody>
        </table></div>}
    </div>
  </>;
}
