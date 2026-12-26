import { useEffect, useRef, useState } from "react";
import { api, errorText } from "./api";
import type { WorkflowEventEnvelope } from "./generated/workflow";

export function useLoad<T>(load: (signal: AbortSignal) => Promise<T>, refreshKey = "") {
  const [state, setState] = useState<{ data?: T; error?: unknown; loading: boolean }>({ loading: true });
  useEffect(() => {
    const controller = new AbortController();
    setState((previous) => ({ data: previous.data, loading: true }));
    void (async () => {
      try {
        const data = await load(controller.signal);
        if (!controller.signal.aborted) setState({ data, loading: false });
      } catch (error) {
        if (!controller.signal.aborted) setState({ error, loading: false });
      }
    })();
    return () => controller.abort();
  }, [load, refreshKey]);
  return { ...state, message: state.error ? errorText(state.error) : "" };
}

export function parseRefs(refs: string): Record<string, unknown> {
  try {
    const value: unknown = JSON.parse(refs);
    if (value && typeof value === "object" && !Array.isArray(value)) return value as Record<string, unknown>;
  } catch { /* A malformed refs payload is not evidence. */ }
  return {};
}

// Older BFFs ignore named=false and emit named events. EventSource has no wildcard listener.
const legacyEventTypes = [
  "stage_admittance", "environment_bootstrap", "environment_bootstrap_replay", "environment_ready",
  "workspace_prepared", "preflight", "instrumented", "build", "app_launch", "fixture_reset", "worker_trial",
  "trial_result", "rapid", "report_persisted", "cleanup", "attempt_recovered", "operation_reconciled",
  "operation_skipped", "operation_requires_reconcile", "cleanup_claimed", "cleanup_deferred", "cleanup_finished",
  "cancel_requested", "cancel_state", "approval_decision", "pause_requested", "resume_requested",
  "reconcile_completed", "review_conclusion",
];

type StreamState = {
  phase: "idle" | "connecting" | "connected" | "waiting" | "interrupted";
  cursor: number;
  events: WorkflowEventEnvelope[];
  gap: boolean;
  reportEvent?: WorkflowEventEnvelope;
  cancelEvent?: WorkflowEventEnvelope;
};
const idle: StreamState = { phase: "idle", cursor: 0, events: [], gap: false };

export function useRunEvents(id: string, enabled: boolean): StreamState {
  const [state, setState] = useState(idle);
  // RunWorkspace is keyed by Run ID, so a new Run gets a fresh cursor.
  const lastSeq = useRef(0);
  useEffect(() => {
    if (!enabled) {
      setState((current) => ({ ...current, phase: "idle" }));
      return;
    }
    let stream: EventSource;
    let timer: number;
    let retryMs = 1000;
    const connect = () => {
      let opened = false;
      setState((current) => ({ ...current, phase: "connecting" }));
      stream = api.events(id, lastSeq.current);
      stream.onopen = () => {
        opened = true;
        retryMs = 1000;
        setState((current) => ({ ...current, phase: "connected" }));
      };
      const onEvent = (message: MessageEvent<string>) => {
        let event: WorkflowEventEnvelope;
        try {
          event = JSON.parse(message.data) as WorkflowEventEnvelope;
          if (event.run_id !== id || !Number.isSafeInteger(event.seq) || event.seq <= lastSeq.current ||
              String(event.seq) !== message.lastEventId || typeof event.refs !== "string" ||
              typeof event.ts !== "string" || typeof event.stage !== "string" ||
              typeof event.task_id !== "string" || typeof event.type !== "string" ||
              typeof event.status !== "string" || typeof event.elapsed_ms !== "number") return;
        } catch { return; }
        const gap = event.seq !== lastSeq.current + 1;
        lastSeq.current = event.seq;
        setState((current) => ({
          ...current, cursor: event.seq, gap: current.gap || gap,
          events: [...current.events.slice(-199), event],
          reportEvent: event.type === "report_persisted" && event.status === "done" ? event : current.reportEvent,
          cancelEvent: event.type === "cancel_state" ? event : current.cancelEvent,
        }));
      };
      stream.onmessage = onEvent;
      legacyEventTypes.forEach((type) => stream.addEventListener(type, onEvent as EventListener));
      stream.onerror = () => {
        stream.close();
        setState((current) => ({ ...current, phase: opened ? "waiting" : "interrupted" }));
        timer = window.setTimeout(connect, retryMs);
        retryMs = Math.min(retryMs * 2, 10000);
      };
    };
    connect();
    return () => {
      window.clearTimeout(timer);
      stream?.close();
    };
  }, [id, enabled]);
  return state;
}
