import { useId } from "react";
import type { Run } from "../api";
import type { WorkflowEventEnvelope } from "../generated/workflow";
import { parseRefs } from "../hooks";
import { eventReasons, readM1aTimeline } from "./m1aEvidence";
import type { Fact, State } from "./m1aEvidence";

const labels: Record<State, [string, string]> = {
  unobserved: ["未见开始", "neutral"], unknown: ["状态未知", "amber"], pending: ["未开始", "neutral"],
  admitted: ["已准入", "info"], running: ["执行中", "info"], done: ["已完成", "positive"],
  passed: ["断言通过", "positive"], skipped: ["已跳过", "neutral"], blocked: ["已阻塞", "danger"],
  failed: ["失败", "danger"], inconclusive: ["判定不明", "amber"], cleanup_pending: ["待清理", "amber"],
};
const artifactKeys = ["capabilities", "jdk", "plan", "snapshot", "anchors", "artifact", "fixture", "report", "manifest", "result_ref"];

function Badge({ state, sharedReceipt = false }: { state: State; sharedReceipt?: boolean }) {
  const [label, tone] = labels[state];
  return <span className={`badge ${tone}`}>{sharedReceipt && state === "running" ? "回执已开启" : label}</span>;
}

function Source({ fact }: { fact: Fact }) {
  const { event, operation } = fact;
  const refs = event ? parseRefs(event.refs) : {};
  const opId = operation?.op_id ?? (typeof refs.op_id === "string" ? refs.op_id : undefined);
  const artifacts = artifactKeys.flatMap((key) => typeof refs[key] === "string" && refs[key]
    ? [[key, refs[key]]] : []);
  if (operation?.result_ref && !artifacts.some(([, value]) => value === operation.result_ref)) {
    artifacts.push(["result_ref", operation.result_ref]);
  }
  return <>
    {event && <div>事件 <code>#{event.seq} · {event.type} · {event.status}</code></div>}
    {opId && <div>操作 <code>{opId}{operation && ` · ${operation.state}`}</code></div>}
    {eventReasons(event).map((reason) => <div key={reason}>原因 <code>{reason}</code></div>)}
    {artifacts.map(([key, value]) => <div key={key}>{key} <code>{value}</code></div>)}
  </>;
}

function Duration({ duration }: { duration: NonNullable<Fact["duration"]> }) {
  const text = duration.ms < 1000 ? `${duration.ms} 毫秒` :
    `${(duration.ms / 1000).toLocaleString(undefined, { maximumFractionDigits: 3 })} 秒`;
  return <span className="timeline-time">{duration.approximate ? `约 ${text}（记录间隔）` : text}</span>;
}

const factKey = (fact: Fact) => fact.operation?.op_id ?? fact.event?.seq ?? fact.state;
const sharedReceipt = (key: string) => key.endsWith(":fixture_reset") || key.endsWith(":app_launch");

export function M1aTimeline({ run, events, gap }: { run: Run; events: WorkflowEventEnvelope[]; gap: boolean }) {
  const titleId = useId();
  const timeline = readM1aTimeline(run, events, gap);
  const { current, latest, latestEvent, interruption, outcome } = timeline;
  const outcomeReasons = eventReasons(outcome);
  const running = current ? latest?.children.filter((step) => !sharedReceipt(step.key) &&
    step.facts.some((fact) => fact.state === "running"))
    .map((step) => step.label).join(" / ") : "";
  const currentStep = running || (current && latestEvent?.stage === "build" ? "构建" :
    current && latestEvent?.stage === "run" ? "试验回执" : "");
  return <section className="panel workflow-timeline" aria-labelledby={titleId}>
    <h2 id={titleId}>M1a 工作流时间线</h2>
    {!timeline.m1a ? <p>未找到 M1a 单入口证据。此 Run 可能来自旧版或其他流程；请查看下方的已提交事件。</p> : <>
      <p className="timeline-activity" role="status">
        {interruption ? <>恢复后状态未知 · <SourceInline event={interruption} /></> :
          latest ? <>{current ? "当前阶段" : "最近阶段记录"}：<strong>{latest.label}</strong> <Badge state={latest.state} />
            {currentStep && <span>· {currentStep}</span>}</> :
          "当前阶段无法确认。"}
      </p>
      <p>状态来自已提交事件和操作回执。已准入表示通过检查，完成状态需有结束证据。</p>
      {outcome && <p>尝试结果 <code>#{outcome.seq} · {outcome.status}</code>
        {outcomeReasons.length > 0 && <> · <code>{outcomeReasons.join(" / ")}</code></>}</p>}
      {timeline.limited && <p>事件窗口缺少早期记录或有序号缺口。缺失的阶段或模式无法从回执确认时，显示为未知。</p>}
      <ol className="timeline-stages" role="list">
        {timeline.rows.map(({ id, label, state, recorded, children }, index) => {
          const traces = children.flatMap(({ key, label, facts }) => facts.filter((fact) => fact.event || fact.operation)
            .map((fact) => ({ key: `${key}:${factKey(fact)}`, label, fact })));
          const reasons = [...new Set([recorded, ...traces.map(({ fact }) => fact)]
            .flatMap((fact) => eventReasons(fact?.event)))];
          return <li key={id} aria-current={current === id ? "step" : undefined}>
            <div className="timeline-line"><span className="step-number" aria-hidden="true">{index + 1}</span>
              <h3>{label}</h3><Badge state={state} /></div>
            {reasons.length > 0 && <p className="timeline-reason">原因：<code>{reasons.join(" / ")}</code></p>}
            {children.length > 0 && <ul className="timeline-steps" role="list">{children.map((step) => <li key={step.key}>
              {step.label}
              {step.facts.map((fact) => <div key={factKey(fact)} className="timeline-line">
                <Badge state={fact.state} sharedReceipt={sharedReceipt(step.key)} />
                {fact.duration && <Duration duration={fact.duration} />}
              </div>)}
            </li>)}</ul>}
            {(recorded || traces.length > 0) && <details>
              <summary>查看阶段证据</summary>
              {recorded && <Source fact={recorded} />}
              {traces.length > 0 && <ul className="timeline-traces">{traces.map(({ key, label, fact }) => <li key={key}>
                <strong>{label}</strong><Source fact={fact} />
              </li>)}</ul>}
            </details>}
          </li>;
        })}
      </ol>
      {timeline.task && <details>
        <summary>持久化任务</summary>
        <div>任务 <code>{timeline.task.task_id} · {timeline.task.kind} · {timeline.task.status}</code></div>
        {timeline.task.checkpoint_ref && <div>检查点 <code>{timeline.task.checkpoint_ref}</code></div>}
      </details>}
    </>}
    {timeline.unattributedFailure && <p>失败阶段无法定位：<SourceInline event={timeline.unattributedFailure} /></p>}
    {timeline.unplaced.length > 0 && <div className="timeline-unplaced">
      <h3>未归入阶段的操作回执</h3>
      <ul className="timeline-traces">{timeline.unplaced.map(({ key, label, fact }) => <li key={key}>
        <div className="timeline-line">{label} <Badge state={fact.state} /></div>
        <Source fact={fact} />
      </li>)}</ul>
    </div>}
  </section>;
}

function SourceInline({ event }: { event: WorkflowEventEnvelope }) {
  const reasons = eventReasons(event);
  return <code>#{event.seq} · {event.stage} · {event.type}{reasons.length > 0 && ` · ${reasons.join(" / ")}`}</code>;
}
