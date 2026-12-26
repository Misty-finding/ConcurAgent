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
