import type { ReactNode } from "react";

const labels: Record<string, [string, string]> = {
  draft: ["plan-only", "info"], planned: ["plan-only", "info"], "plan-only": ["plan-only", "info"],
  running: ["running", "info"], waiting: ["waiting approval", "amber"],
  waiting_approval: ["waiting approval", "amber"], waiting_for_approval: ["waiting approval", "amber"],
  confirmed: ["confirmed", "positive"], not_reproduced: ["not reproduced", "neutral"],
  inconclusive: ["inconclusive", "amber"], partial: ["partial", "amber"],
  blocked: ["blocked", "danger"], blocked_needs_evidence: ["blocked · needs evidence", "danger"],
  cleanup_pending: ["cleanup pending", "amber"], failed: ["failed", "danger"],
  cancelled: ["cancelled", "neutral"], paused: ["paused", "amber"],
};

const runProgressLabels: Record<string, string> = {
  waiting: "待启动", running: "执行中", done: "已完成", completed: "已完成", failed: "执行未成功",
  blocked: "试验受阻", cleanup_pending: "待确认清理", partial: "部分完成", unknown: "状态待核对",
  paused: "已暂停", cancelled: "已取消",
};

export function runProgressLabel(recordStatus: string, workflowStatus?: string | null) {
  const status = workflowStatus ?? (recordStatus === "running" ? "unknown" : recordStatus);
  return Object.hasOwn(runProgressLabels, status) ? runProgressLabels[status] : status;
}

export function Status({ value }: { value: string }) {
  const [label, tone] = Object.hasOwn(labels, value) ? labels[value] : [value, "neutral"];
  return <span className={`badge ${tone}`}>{label}</span>;
}

export function Panel({ title, children }: { title: string; children: ReactNode }) {
  return <section className="panel"><h2>{title}</h2>{children}</section>;
}

export function Notice({ children }: { children: ReactNode }) {
  return <p className="notice" role="status">{children}</p>;
}
