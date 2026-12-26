import type { AnalysisUnit, ReviewConclusion, WorkflowReport } from "./generated/workflow";

export type Mode = "offline" | "read_only" | "control";
type Session = { authenticated: true; mode: Exclude<Mode, "offline">; dev_origin: string | null };
type SessionResponse = Session & { csrf_token: string };

type Fact = { value: string; path: string; basis: string };
export type ProjectSummary = {
  project_id: string; resolved_root: string; metadata_digest: string; build_files: string[];
  java_level: Fact | null; spring_boot: Fact | null; modules: Fact[];
  evidence_sources: { path: string; kind: "test" | "historical_report" }[];
  capabilities: ("local_inventory" | "historical_report")[]; gaps: string[]; partial: boolean;
};
export type ResolvedUnit = AnalysisUnit & {
  build_file: string | null; startup_module: string | null; entrypoint: string | null;
  technologies: [string, string][]; dynamic_supported: boolean; note: string;
};
export type SuiteInventory = {
  schema_version: 1; units: ResolvedUnit[];
  gaps: { code: string; path: string; unit_id: string | null }[];
};
export type Inspection = ProjectSummary | SuiteInventory;

type Task = {
  run_id: string; task_id: string; kind: string; unit_path: string; stage: string;
  status: "pending" | "running" | "done" | "failed" | "cancelled";
  checkpoint_ref: string | null; created_at: string; updated_at: string;
};
type OperationState = "pending" | "running" | "done" | "failed" | "unknown" | "cleanup_pending";
type Operation = {
  op_id: string; run_id: string; task_id: string; kind: "app_launch" | "fixture_reset" |
    "worker_trial" | "cleanup" | "build" | "environment_bootstrap";
  input_hash: string; state: OperationState; result_ref: string | null;
  started_at: string; finished_at: string | null;
};
export type Run = {
  run_id: string; root: string; status: string; revision: number; cursor: string;
  created_at: string; schema_version: number; tasks: Task[]; operations: Operation[];
};
type RunModules = { run_id: string; run_tasks: Task[] };
type Environment = { run_id: string; environment_bootstrap: Operation[]; cleanup: Operation[] };
export type Evidence = { run_id: string; ref: string; sha256: string; size_bytes: number; text: string };
export type ApprovalDecision = { decision: "approve" | "reject"; plan_ref: string; action_hash: string };
type ApprovalTicket = Omit<ApprovalDecision, "decision"> & {
  approval_hash: string; run_id: string; status: "pending" | "approved" | "rejected" | "stale" | "consumed";
  expires_at: string; created_at: string; decided_at: string | null;
};
type Recorded = { status: "recorded"; idempotent_replay: boolean };
type RecoveryReport = {
  schema_version: 1; run_id: string; recovered_ops: string[]; unknown_ops: string[];
  cleanup_results: { schema_version: 1; op_id: string; state: "done" | "failed" | "cleanup_pending" }[];
  skipped_done: string[];
};
type CancelReport = RecoveryReport & { cleanup_state: "requested" | "cleaning" | "done" | "cleanup_pending" };

const errorCodes = new Set([
  "unauthenticated", "csrf_required", "forbidden_host", "forbidden_origin", "invalid_request",
  "artifact_not_found", "run_not_found", "report_not_found", "bad_reference", "project_inspection_failed",
  "stale_approval", "unknown_approval", "stale_owner_epoch", "cancel_request_key_conflict",
]);

export class BffError extends Error {
  constructor(readonly status: number, readonly code = "") {
    super(`BFF ${status}${code ? ` · ${code}` : ""}`);
  }
}

export function errorText(error: unknown): string {
  return error instanceof BffError ? error.message : "无法完成 BFF 请求，请检查本地连接后重试。";
}

let auth: { csrf: string; mode: Session["mode"] } | undefined;

async function request(path: string, init?: RequestInit): Promise<Response> {
  const response = await fetch(path, {
    ...init, credentials: "same-origin", cache: "no-store", redirect: "error",
  });
  if (!response.ok) {
    const data: unknown = await response.json().catch(() => null);
    const detail = data && typeof data === "object" && "detail" in data ? data.detail : null;
    throw new BffError(response.status, typeof detail === "string" && errorCodes.has(detail) ? detail : "");
  }
  return response;
}

async function json<T>(path: string, init?: RequestInit): Promise<T> {
  return (await request(path, init)).json() as Promise<T>;
}

function post<T>(path: string, body: object, control: boolean): Promise<T> {
  if (!auth) return Promise.reject(new BffError(401, "unauthenticated"));
  if (control && auth.mode !== "control") return Promise.reject(new BffError(403));
  return json<T>(path, {
    method: "POST", body: JSON.stringify(body),
    headers: { "Content-Type": "application/json", "X-CSRF-Token": auth.csrf },
  });
}

function segment(value: string): string {
  if (!value || value === "." || value === "..") throw new BffError(400, "bad_reference");
  return encodeURIComponent(value);
}

const runPath = (id: string) => `/api/runs/${segment(id)}`;
const keyed = <T>(id: string, action: string, requestKey: string) =>
  post<T>(`${runPath(id)}/${action}`, { request_key: requestKey }, true);

export const api = {
  async session(signal?: AbortSignal): Promise<Session> {
    try {
      const { csrf_token, ...session } = await json<SessionResponse>("/api/session", { signal });
      if (session.authenticated !== true || (session.mode !== "read_only" && session.mode !== "control") ||
          typeof csrf_token !== "string" || !csrf_token) throw new BffError(401);
      if (signal?.aborted) throw new DOMException("Session request aborted", "AbortError");
      auth = { csrf: csrf_token, mode: session.mode };
      return session;
    } catch (error) {
      if (!signal?.aborted) auth = undefined;
      throw error;
    }
  },
  inspect: (path: string, suite: boolean) => post<Inspection>("/api/projects/inspect", { path, suite }, false),
  run: (id: string, signal?: AbortSignal) => json<Run>(runPath(id), { signal }),
  modules: (id: string, signal?: AbortSignal) => json<RunModules>(`${runPath(id)}/modules`, { signal }),
  events: (id: string, afterSeq: number) => new EventSource(`${runPath(id)}/events?after_seq=${afterSeq}&named=false`),
  report: (id: string, signal?: AbortSignal) => json<WorkflowReport>(`${runPath(id)}/report`, { signal }),
  environment: (id: string, signal?: AbortSignal) => json<Environment>(`/api/environments/${segment(id)}`, { signal }),
  artifact: async (id: string, sha: string, signal?: AbortSignal) =>
    (await request(`${runPath(id)}/artifacts/${segment(sha)}`, { signal })).text(),
  evidence: (id: string, sha: string, signal?: AbortSignal) =>
    json<Evidence>(`${runPath(id)}/evidence/${segment(sha)}`, { signal }),
  approval: (id: string, hash: string, body: ApprovalDecision) =>
    post<ApprovalTicket>(`${runPath(id)}/approvals/${segment(hash)}`, body, true),
  cancel: (id: string, key: string) => keyed<CancelReport>(id, "cancel", key),
  pause: (id: string, key: string) => keyed<Recorded>(id, "pause", key),
  resume: (id: string, key: string) => keyed<Recorded>(id, "resume", key),
  reconcile: (id: string, key: string) => keyed<RecoveryReport>(id, "reconcile", key),
  review: (id: string, key: string, review: ReviewConclusion) =>
    post<Recorded>(`${runPath(id)}/reviews`, { request_key: key, review }, true),
};
