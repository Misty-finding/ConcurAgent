import type { ArtifactRef, WorkflowReport } from "./generated/workflow";

export type WorkflowReportFormat = "markdown" | "html";

type Value = string | number | boolean;
type Field = [label: string, ...values: Value[]];
type Section = { title: string; fields?: Field[]; children?: Section[] };

const title = "Workflow report";
const scope = "From the persisted workflow report. Evidence is cited by logical reference and SHA-256; artifact contents are not included.";
const none = "None recorded.";

function citations(role: string, refs: ArtifactRef[] = []): Field[] {
  const label = `${role} (ref / SHA-256)`;
  // Storage paths belong to the producing machine; keep the portable identity and its role.
  return refs.length ? refs.map(({ ref, sha256 }) => [label, ref, sha256]) : [[label, none]];
}

function reportDocument(report: WorkflowReport): Section {
  const budget = report.budget_summary;
  return {
    title,
    fields: [
      ["Schema version", report.schema_version ?? 1],
      ["Snapshot SHA-256 (recorded)", report.snapshot_sha256],
      ["Verdict", report.verdict],
      ["Java 8 runtime evidence", report.java8_runtime_evidence],
    ],
    children: [
      { title: "Evidence gaps", fields: report.gaps?.map((gap) => ["Gap", gap]) },
      { title: "Cleanup", fields: [["State", report.cleanup_state]] },
      {
        title: "Analysis units",
        children: report.units?.map((unit, index) => ({
          title: `Unit ${index + 1}`,
          fields: [["Unit ID", unit.unit_id], ["Name", unit.name], ["Kind", unit.kind], ["Root path", unit.root_path]],
          children: unit.module_inventory?.map((module, moduleIndex) => ({
            title: `Module ${moduleIndex + 1}`,
            fields: [
              ["Module ID", module.module_id], ["Path", module.path], ["Build file", module.build_file],
              ...citations("Module source", module.source_ref ? [module.source_ref] : []),
            ],
          })),
        })),
      },
      {
        title: "Trials",
        children: report.trials?.map((trial, index) => ({
          title: `Trial ${index + 1}`,
          fields: [
            ["Trial ID", trial.trial_id], ["Mode", trial.mode], ["Seed", trial.seed],
            ["Status", trial.status], ["Assertions passed", trial.assertions_passed],
            ["Fixture SHA-256", trial.fixture_digest], ...citations("Trial artifact", trial.artifact_refs),
          ],
        })),
      },
      {
        title: "Candidates",
        children: report.candidates?.map((candidate, index) => ({
          title: `Candidate ${index + 1}`,
          fields: [
            ["Candidate ID", candidate.candidate_id], ["Claim", candidate.claim],
            ...citations("Candidate source", candidate.source_refs),
            ...citations("Candidate evidence", candidate.evidence_refs),
          ],
        })),
      },
      {
        title: "Reviews",
        children: report.reviews?.map((review, index) => ({
          title: `Review ${index + 1}`,
          fields: [
            ["Review ID", review.review_id], ["Candidate ID", review.candidate_id],
            ["Review session", review.review_session], ["Review verdict", review.verdict],
            ["Rationale", review.rationale], ...citations("Review source", review.source_refs),
          ],
        })),
      },
      {
        title: "Budget",
        fields: [
          ["Profile", budget.profile_id], ["Requests used / limit", budget.requests_used, budget.max_requests],
          ["Tokens used / limit", budget.tokens_used, budget.max_tokens],
        ],
      },
    ],
  };
}

function printable(value: Value): string {
  if (typeof value === "number" && !Number.isSafeInteger(value)) {
    return "Exact value unavailable (outside safe integer range).";
  }
  return String(value).replace(/[\u0000-\u001f\u007f-\u009f\u2028-\u202e\u2066-\u2069]/g, (char) => {
    if (char === "\r") return "\\r";
    if (char === "\n") return "\\n";
    if (char === "\t") return "\\t";
    return `\\u${char.charCodeAt(0).toString(16).padStart(4, "0")}`;
  });
}

function markdownValue(value: Value): string {
  const body = printable(value) || '""';
  let width = 1;
  for (const run of body.matchAll(/`+/g)) width = Math.max(width, run[0].length + 1);
  const fence = "`".repeat(width);
  const pad = width > 1 || (body.startsWith(" ") && body.endsWith(" ") && body.trim()) ? " " : "";
  return `${fence}${pad}${body}${pad}${fence}`;
}

const entities: Record<string, string> = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };

function htmlValue(value: Value): string {
  const body = printable(value) || '""';
  return `<code>${body.replace(/[&<>"']/g, (char) => entities[char])}</code>`;
}

function renderSection(section: Section, level: number, format: WorkflowReportFormat): string[] {
  const html = format === "html";
  const lines = html ? [`<h${level}>${section.title}</h${level}>`] : [`${"#".repeat(level)} ${section.title}`, ""];
  if (level === 1) lines.push(...(html ? [`<p>${scope}</p>`] : [scope, ""]));
  if (section.fields?.length) {
    if (html) lines.push("<ul>");
    for (const [label, ...values] of section.fields) {
      const content = values.map(html ? htmlValue : markdownValue).join(" · ");
      lines.push(html ? `<li>${label}: ${content}</li>` : `- ${label}: ${content}`);
    }
    lines.push(html ? "</ul>" : "");
  } else if (!section.children?.length) {
    lines.push(...(html ? [`<p>${none}</p>`] : [none, ""]));
  }
  for (const child of section.children ?? []) {
    for (const line of renderSection(child, level + 1, format)) lines.push(line);
  }
  return lines;
}

/** Render only the report's persisted fields, in their original sequence, without reading evidence. */
export function renderWorkflowReport(report: WorkflowReport, format: WorkflowReportFormat): string {
  const body = renderSection(reportDocument(report), 1, format).join("\n");
  if (format === "markdown") return body;
  return [
    "<!doctype html>", '<html lang="en">', "<head>", '<meta charset="utf-8">',
    `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; base-uri 'none'; form-action 'none'">`,
    `<title>${title}</title>`, "</head>", "<body>", "<main>", body, "</main>", "</body>", "</html>", "",
  ].join("\n");
}
