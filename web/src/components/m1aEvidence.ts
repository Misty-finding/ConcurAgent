import type { Run } from "../api";
import type { WorkflowEventEnvelope } from "../generated/workflow";
import { parseRefs } from "../hooks";

type Event = WorkflowEventEnvelope;
type Operation = Run["operations"][number];
type TrialMode = "serial" | "parallel";
type StageId = "preflight" | "environment" | TrialMode | "rapid" | "cleanup" | "report";
type OperationEvidence = { start?: Event; mode?: TrialMode; last: Event };
export type State = "unobserved" | "unknown" | "pending" | "admitted" | "running" | "done" |
  "passed" | "skipped" | "blocked" | "failed" | "inconclusive" | "cleanup_pending";

export type Fact = {
  state: State;
  event?: Event;
  operation?: Operation;
  duration?: { ms: number; approximate: boolean };
};

const stages = [
  { id: "preflight", label: "能力与 JDK 预检" },
  { id: "environment", label: "环境与工作副本" },
  { id: "serial", label: "串行基线" },
  { id: "parallel", label: "并行试验" },
  { id: "rapid", label: "RAPID 分析" },
  { id: "cleanup", label: "资源清理" },
  { id: "report", label: "报告归档" },
] as const;

const taskId = "group-buy-market";
const operationStates = new Set<string>(["pending", "running", "done", "failed", "unknown", "cleanup_pending"]);
const recoveryEvents = new Set(["operation_reconciled", "operation_requires_reconcile",
  "cleanup_claimed", "cleanup_deferred", "cleanup_finished"]);
const operationLabels: Record<Operation["kind"], string> = {
  environment_bootstrap: "启动实验室", build: "构建", fixture_reset: "重置 fixture",
  app_launch: "启动应用", worker_trial: "执行试验", cleanup: "清理资源",
};
const trialOperations = ["build", "fixture_reset", "app_launch", "worker_trial"] as const;

function trialMode(value: unknown): TrialMode | undefined {
  return value === "serial" || value === "parallel" ? value : undefined;
}

function stageId(stage: string, mode?: TrialMode): StageId | undefined {
  if (stage === "build" || stage === "run") return mode;
  return stages.some((item) => item.id === stage && stage !== "serial" && stage !== "parallel")
    ? stage as StageId : undefined;
}

function eventState(status: string): State {
  if (operationStates.has(status) || status === "passed" || status === "skipped" || status === "inconclusive") {
    return status as State;
  }
  if (status === "allow") return "admitted";
  if (status === "blocked" || status === "blocked_needs_evidence" || status === "partial") return "blocked";
  return "unknown";
}

export function eventReasons(event?: Event): string[] {
  if (!event) return [];
  const refs = parseRefs(event.refs);
  return [...new Set([refs.reason, ...(Array.isArray(refs.reasons) ? refs.reasons : []),
    refs.error_code, refs.inspect_error, refs.error].filter((value): value is string =>
    typeof value === "string" && !!value.trim()))];
}

const isTerminal = (state?: State) => state === "done" || state === "failed";
const timestamp = (value: string) => Date.parse(/^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$/.test(value)
  ? value.replace(" ", "T") + "Z" : /(?:Z|[+-]\d\d:\d\d)$/.test(value) ? value : "");

export function readM1aTimeline(run: Run, events: Event[], gap: boolean) {
  const observed = events.filter((event) => event.run_id === run.run_id);
  const task = run.tasks?.find((item) => item.task_id === taskId && item.kind === "single_entry");
  const operations = run.operations ?? [];
  const runnerEvents = observed.filter((event) => event.task_id === taskId);
  const m1a = !!task || runnerEvents.some((event) => event.type === "stage_admittance" &&
    parseRefs(event.refs).profile_id === "single-entry-m1a");
  const limited = gap || observed[0]?.seq > 1;
  // A contiguous interval is needed when interpreting context that isn't on the
  // event itself. Earlier gaps do not invalidate an independently observed pair.
  const positions = new Map(observed.map((event, index) => [event.seq, index]));
  const contiguous = (start: Event, end: Event) => end.seq >= start.seq &&
    positions.get(end.seq)! - positions.get(start.seq)! === end.seq - start.seq;

  const stageFacts = new Map<StageId, Fact>();
  const eventSteps = new Map<string, Fact>();
  const opEvents = new Map<string, OperationEvidence>();
  let cleanupStart: Event | undefined;
  let reportStart: Event | undefined;
  let admission: { event: Event; mode?: TrialMode } | undefined;
  let activity: { stage?: StageId; event: Event } | undefined;
  let interruption: Event | undefined;
  let outcome: Event | undefined;
  let unattributedFailure: Event | undefined;

  if (m1a) for (const event of runnerEvents) {
    const { type, stage, status } = event;
    const refs = parseRefs(event.refs);
    const opId = typeof refs.op_id === "string" ? refs.op_id : undefined;
    let mode = trialMode(refs.mode) ?? (Array.isArray(refs.inputs) ? trialMode(refs.inputs[0]) : undefined);
    if (type === "instrumented") mode = "parallel"; // Emitted only inside the parallel build.
    if (type === "stage_failed" && admission?.event.stage === stage && contiguous(admission.event, event)) {
      mode ??= admission.mode;
    }
    const parent = stageId(stage, mode ?? (opId ? opEvents.get(opId)?.mode : undefined));
    const fact: Fact = { state: eventState(status), event };

    if (type === "attempt_started" && stage === "preflight") {
      interruption = undefined;
      outcome = undefined;
      stageFacts.set("preflight", fact);
    } else if (type === "attempt_finished") {
      outcome = event;
      continue;
    } else if (type === "attempt_recovered" && status === "unknown") {
      interruption = event;
      continue;
    } else if (type === "stage_admittance") {
      admission = { event, mode };
      if (parent) stageFacts.set(parent, fact);
      if (stage === "build" && mode) eventSteps.set(`${mode}:build`, fact);
      if (stage === "cleanup" && status === "allow") cleanupStart = event;
      if (stage === "report") reportStart = event;
    } else if (type === "stage_failed") {
      if (parent) stageFacts.set(parent, fact);
      else unattributedFailure = event;
      if (stage === "build" && mode) eventSteps.set(`${mode}:build`, fact);
    } else if (stage === "environment" && (type === "environment_ready" || type === "workspace_prepared")) {
      eventSteps.set(type, fact);
    } else if (stage === "build" && type === "instrumented") {
      eventSteps.set(type, fact);
    } else if (stage === "run" && type === "trial_result" && mode) {
      eventSteps.set(`${mode}:trial_result`, fact);
    } else if (parent && (
      (stage === "preflight" && type === "preflight") || (stage === "rapid" && type === "rapid") ||
      (stage === "report" && (type === "report_persisted" || type === "report_failed")) ||
      (stage === "cleanup" && type === "cleanup" && !opId)
    )) {
      stageFacts.set(parent, fact);
    } else if (opId && operationStates.has(status) && (Object.hasOwn(operationLabels, type) ||
      type === "environment_bootstrap_replay" || recoveryEvents.has(type))) {
      const previous = opEvents.get(opId);
      opEvents.set(opId, {
        start: status === "running" ? event : type === previous?.start?.type ? previous.start : undefined,
        mode: mode ?? previous?.mode, last: event,
      });
      if (stage === "recovery") continue;
    } else {
      continue;
    }
    activity = { stage: parent, event };
  }

  const active = m1a && !outcome && !interruption && !gap && run.status === "running" && (!task || task.status === "running");
  const missing: Fact = { state: m1a && !limited && (active || task?.status === "pending") ? "unobserved" : "unknown" };
  // A durable terminal receipt cannot regress. A committed event can advance
  // a stale nonterminal receipt while the Run detail refresh is in flight.
  function operationFact(operation?: Operation, record?: OperationEvidence): Fact {
    const event = record?.last;
    const fromEvent = event && eventState(event.status);
    const saved = operation?.state;
    const advanced = isTerminal(fromEvent) || ((saved === "running" || saved === "pending") && fromEvent !== "pending");
    const state = fromEvent && (!saved || (!isTerminal(saved) && advanced)) ? fromEvent : saved ?? "unknown";
    const source = event && fromEvent === state ? event : undefined;
    const start = record?.start;
    let duration: Fact["duration"];
    if (source && isTerminal(state) && !recoveryEvents.has(source.type) &&
        !["fixture_reset", "app_launch", "environment_bootstrap_replay"].includes(source.type)) {
      if (source.elapsed_ms > 0 && Number.isFinite(source.elapsed_ms)) {
        duration = { ms: source.elapsed_ms, approximate: false };
      } else if (start && contiguous(start, source)) {
        const ms = timestamp(source.ts) - timestamp(start.ts);
        if (ms > 0 && Number.isFinite(ms)) duration = { ms, approximate: true };
      }
    }
    return { state, event: source, operation, duration };
  }

  const opSteps = new Map<string, Fact[]>();
  const unplaced: { key: string; label: string; fact: Fact }[] = [];
  const receipts = new Map(operations.map((operation) => [operation.op_id, operation]));
  for (const id of new Set([...receipts.keys(), ...opEvents.keys()])) {
    const operation = receipts.get(id);
    const record = opEvents.get(id);
    const type = record?.last.type;
    const reportedKind = type === "environment_bootstrap_replay" ? "environment_bootstrap"
      : type && recoveryEvents.has(type) && record ? parseRefs(record.last.refs).kind : type;
    const kind = operation?.kind ?? reportedKind;
    if (typeof kind !== "string" || !Object.hasOwn(operationLabels, kind)) continue;
    const fact = operationFact(operation, record);
    const mode = record?.mode;
    const runnerOp = m1a && (!operation || operation.task_id === taskId);
    const key = runnerOp && (kind === "environment_bootstrap" || kind === "cleanup" ? kind : mode && `${mode}:${kind}`);
    if (key) opSteps.set(key, [...opSteps.get(key) ?? [], fact]);
    else if (runnerOp || kind === "cleanup" || fact.state === "unknown" || fact.state === "cleanup_pending") {
      unplaced.push({ key: id, label: operationLabels[kind as Operation["kind"]],
        fact: fact.state === "running" ? { ...fact, state: "unknown" } : fact });
    }
  }

  // A detail read may already contain receipts ahead of the replay cursor.
  const hasUnplacedWork = unplaced.some(({ fact }) => fact.operation?.task_id === taskId && fact.state !== "pending");
  const hasLaterReceipt = (id: StageId) => stages.slice(stages.findIndex((stage) => stage.id === id) + 1)
    .some(({ id: later }) => later === "environment" ? opSteps.has("environment_bootstrap")
      : later === "cleanup" ? opSteps.has("cleanup") : trialOperations.some((kind) => opSteps.has(`${later}:${kind}`)));
  const qualify = (fact: Fact, id: StageId): Fact => fact.state === "running" &&
    (!active || (activity && activity.stage !== id) || hasLaterReceipt(id))
    ? { ...fact, state: "unknown" } : fact;
  const opStep = (key: string, label: string, id: StageId) => ({
    key, label, facts: (opSteps.get(key) ?? [eventSteps.get(key) ?? missing]).map((fact) => qualify(fact, id)),
  });
  const eventStep = (key: string, label: string) => ({ key, label, facts: [eventSteps.get(key) ?? missing] });
  const adverse = (facts: Fact[]) => (["cleanup_pending", "failed", "unknown", "running", "pending"] as const)
    .map((state) => facts.find((fact) => fact.state === state)).find((fact) => fact !== undefined);

  const rows = stages.map(({ id, label }) => {
    const recorded = stageFacts.get(id);
    let state = recorded?.state ?? missing.state;
    const children = id === "environment" ? [
      opStep("environment_bootstrap", "启动实验室", id), eventStep("environment_ready", "确认环境就绪"),
      eventStep("workspace_prepared", "准备工作副本"),
    ] : id === "serial" || id === "parallel" ? [
      ...(id === "parallel" ? [eventStep("instrumented", "插桩")] : []),
      ...trialOperations.map((kind) => opStep(`${id}:${kind}`, operationLabels[kind], id)),
      eventStep(`${id}:trial_result`, "试验判定"),
    ] : id === "cleanup" && opSteps.has("cleanup") ? [opStep("cleanup", "清理回执", id)] : [];
    const operationFacts = children.flatMap((step) => opSteps.has(step.key) ? step.facts : []);
    if (state === "admitted" || !recorded) {
      const verdict = id === "environment" ? eventSteps.get("workspace_prepared") : eventSteps.get(`${id}:trial_result`);
      const observedState = adverse(operationFacts)?.state;
      state = verdict?.state ?? observedState ?? state;
      // One owner can finish before the next cleanup receipt exists. Require
      // the complete cleanup interval and explicit done receipts for the group.
      const startSeq = cleanupStart?.seq;
      const endSeq = reportStart?.seq;
      if (id === "cleanup" && cleanupStart && reportStart && contiguous(cleanupStart, reportStart) &&
        startSeq !== undefined && endSeq !== undefined && operationFacts.length && operationFacts.every((fact) =>
        fact.state === "done" && fact.event?.type === "cleanup" &&
        fact.event.seq > startSeq && fact.event.seq < endSeq)) state = "done";
      if ((state === "admitted" && activity?.stage !== id ||
          !recorded && !verdict && operationFacts.length > 0) && !observedState && state !== "done") state = "unknown";
    }
    state = qualify({ state }, id).state;
    return { id, label, state, recorded, children };
  });
  const latest = activity ? rows.find((row) => row.id === activity.stage) : rows.find((row) => row.state === "running");
  const current = active && latest && !hasUnplacedWork && !hasLaterReceipt(latest.id) &&
    (latest.state === "running" || latest.state === "admitted")
    ? latest.id : undefined;
  return { m1a, task, rows, limited, current, latest, latestEvent: activity?.event,
    interruption, outcome, unplaced, unattributedFailure };
}
