import type { AnalysisUnit, ReviewConclusion, ScenarioContract, WorkflowReport } from "./generated/workflow";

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

const managedUnit = "group-buy-market";
const managedPath = "/api/workflow";
export type ManagedProject = { root: string; unit_id: typeof managedUnit };
type ManagedPlan = {
  workflow: "single-entry-m1a"; root: string; unit: ResolvedUnit;
  source_fingerprint: string; output_scope_digest: string; runtime_inputs_digest: string;
  image_id: string; class_major: number; jdk_profile_id: string;
  environment: { profile: string; healthchecks: string[]; fixture_digest: string; bootstrap_required: boolean };
  scenario: ScenarioContract;
  instrumentation_checks: unknown[]; tasks: string[]; approval_action: "execute_m1a";
  actions: { id: string; impact: string; evidence: string[] }[]; blockers: string[];
};
export type ManagedPreview = { plan_digest: string; plan: ManagedPlan };
export type ManagedApproval = ManagedPreview & {
  run_id: string; approval_id: string; action: "execute_m1a";
  status: "approved" | "stale" | "consumed"; expires_at: string;
};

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
export const runKinds = ["legacy", "workflow", "single-entry-m1a"] as const;
export const runListStatuses = ["running", "waiting", "paused", "completed", "failed", "partial", "cancelled"] as const;
type RunKind = typeof runKinds[number];
type RunListStatus = typeof runListStatuses[number];

type RunRecord = {
  run_id: string; root: string; status: string; revision: number; cursor: string;
  created_at: string; schema_version: number;
};
type RunSummary = RunRecord & { kind: RunKind; workflow_status: string | null };
type RunList = { runs: RunSummary[]; next_before: number | null };
export type RunFilters = { before?: number; status?: RunListStatus; kind?: RunKind };

type TaskAttempt = {
  attempt_id: string; run_id: string; task_id: string; attempt_no: number;
  status: "running" | "done" | "failed" | "cancelled" | "unknown";
  artifact_ref: string | null; error_code: string | null; started_at: string; finished_at: string | null;
};
type StageAdmission = {
  seq: number; stage: string; task_id: string; ts: string; status: string; mode: string | null;
};
export type Run = RunRecord & {
  tasks: Task[]; operations: Operation[];
  // Older BFFs serve the record without a workflow snapshot.
  kind?: RunKind;
  attempts?: TaskAttempt[];
  event_cursor?: number;
  workflow_status?: string | null;
  current_stage?: string | null;
  stage_admissions?: StageAdmission[];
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
  "run_scope_not_configured",
  "stale_approval", "unknown_approval", "stale_owner_epoch", "cancel_request_key_conflict",
  "core_not_ready", "workflow_start_failed", "workflow_source_unavailable", "workflow_plan_unavailable",
  "workflow_plan_blocked", "workflow_lab_unsettled", "stale_plan", "request_id_conflict", "approval_consumed", "run_busy",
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

const record = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);
const hex = (value: unknown, length: number) =>
  typeof value === "string" && value.length === length && /^[0-9a-f]+$/.test(value);
const strings = (value: unknown) => Array.isArray(value) && value.every((item) => typeof item === "string");

function managedPreview(value: unknown, project: ManagedProject): value is ManagedPreview {
  if (!record(value) || !hex(value.plan_digest, 64) || !record(value.plan)) return false;
  const plan = value.plan;
  return plan.workflow === "single-entry-m1a" && plan.root === project.root &&
    record(plan.unit) && plan.unit.unit_id === project.unit_id && typeof plan.unit.root_path === "string" &&
    record(plan.environment) && typeof plan.environment.profile === "string" && strings(plan.environment.healthchecks) &&
    hex(plan.environment.fixture_digest, 64) && typeof plan.environment.bootstrap_required === "boolean" &&
    record(plan.scenario) && typeof plan.scenario.entry === "string" &&
    plan.approval_action === "execute_m1a" && strings(plan.tasks) && strings(plan.blockers) &&
    hex(plan.source_fingerprint, 64) && hex(plan.output_scope_digest, 64) && hex(plan.runtime_inputs_digest, 64) &&
    typeof plan.image_id === "string" && typeof plan.jdk_profile_id === "string" && Number.isInteger(plan.class_major) &&
    Array.isArray(plan.instrumentation_checks) && Array.isArray(plan.actions) && plan.actions.length > 0 &&
    plan.actions.every((action) => record(action) && typeof action.id === "string" &&
      typeof action.impact === "string" && strings(action.evidence));
}

function managedApproval(value: unknown, project: ManagedProject): ManagedApproval {
  if (!record(value) || !hex(value.run_id, 32) || !hex(value.approval_id, 32) ||
      value.action !== "execute_m1a" || (value.status !== "approved" && value.status !== "stale" && value.status !== "consumed") ||
      typeof value.expires_at !== "string" || !Number.isFinite(Date.parse(value.expires_at)) ||
      !managedPreview(value, project) || value.plan.blockers.length) throw new BffError(502);
  return value as ManagedApproval;
}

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
  async managedProject(signal: AbortSignal): Promise<ManagedProject | null> {
    try {
      const project = await json<unknown>(`${managedPath}/project`, { signal });
      if (!record(project) || typeof project.root !== "string" || !project.root || project.unit_id !== managedUnit) {
        throw new BffError(502);
      }
      return { root: project.root, unit_id: managedUnit };
    } catch (error) {
      if (error instanceof BffError && error.status === 404) return null;
      throw error;
    }
  },
  async managedPlan(project: ManagedProject): Promise<ManagedPreview> {
    const plan = await post<unknown>(`${managedPath}/plan`, { unit_id: managedUnit }, false);
    if (!managedPreview(plan, project)) throw new BffError(502);
    return plan;
  },
  async managedApprovals(project: ManagedProject, signal: AbortSignal): Promise<ManagedApproval[]> {
    const list = await json<unknown>(`${managedPath}/approvals`, { signal });
    if (!Array.isArray(list) || list.length > 25) throw new BffError(502);
    return list.map((item) => managedApproval(item, project));
  },
  async managedApproval(project: ManagedProject, id: string): Promise<ManagedApproval> {
    if (!hex(id, 32)) throw new BffError(400, "bad_reference");
    const approval = managedApproval(await json<unknown>(`${managedPath}/approvals/${id}`), project);
    if (approval.run_id !== id) throw new BffError(502);
    return approval;
  },
  async approveManagedPlan(project: ManagedProject, preview: ManagedPreview, key: string): Promise<ManagedApproval> {
    const approval = managedApproval(await post<unknown>(`${managedPath}/approvals`, {
      plan_digest: preview.plan_digest, request_id: key,
    }, false), project);
    if (approval.plan_digest !== preview.plan_digest) throw new BffError(502);
    return approval;
  },
  async startManagedRun(approval: ManagedApproval, key: string): Promise<{ run_id: string; replayed: boolean }> {
    if (!hex(approval.run_id, 32)) throw new BffError(400, "bad_reference");
    const started = await post<unknown>(`${managedPath}/runs/${approval.run_id}/start`, {
      plan_digest: approval.plan_digest, approval_id: approval.approval_id, request_id: key,
    }, false);
    if (!record(started) || started.run_id !== approval.run_id || typeof started.replayed !== "boolean") {
      throw new BffError(502);
    }
    return { run_id: approval.run_id, replayed: started.replayed };
  },
  inspect: (path: string, suite: boolean) => post<Inspection>("/api/projects/inspect", { path, suite }, false),
  async runs({ before, status, kind }: RunFilters, signal?: AbortSignal): Promise<RunList> {
    const limit = 25;
    const params = new URLSearchParams({ limit: String(limit) });
    if (before !== undefined) params.set("before", String(before));
    if (status) params.set("status", status);
    if (kind) params.set("kind", kind);
    const page = await json<RunList>(`/api/runs?${params}`, { signal });
    const next = page.next_before;
    if (!Array.isArray(page.runs) || page.runs.length > limit || (next !== null &&
        (!Number.isSafeInteger(next) || next < 1 || (before !== undefined && next >= before)))) {
      throw new BffError(502);
    }
    return page;
  },
  async run(id: string, signal?: AbortSignal): Promise<Run> {
    const run = await json<Run>(runPath(id), { signal });
    if (run.run_id !== id) throw new BffError(502);
    return run;
  },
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
