import assert from "node:assert/strict";
import test from "node:test";
import { renderWorkflowReport } from "../src/reportRendering.ts";

const sha = (digit) => digit.repeat(64);
const artifact = (ref, digit) => ({ ref, sha256: sha(digit), path: `../private-store/${digit}` });
const budget_summary = {
  profile_id: "m1a", requests_used: 2, max_requests: 8, tokens_used: 13, max_tokens: 100,
};
const minimalReport = {
  snapshot_sha256: sha("a"), verdict: "not_reproduced", java8_runtime_evidence: true,
  cleanup_state: "done", budget_summary,
};
const portableReport = {
  ...minimalReport,
  verdict: "partial",
  java8_runtime_evidence: false,
  cleanup_state: "cleanup_pending",
  gaps: [
    "trace truncated",
    "Bytecode 8 / runtime 17: no Java 8 runtime evidence.",
    "M1a 不支持进程崩溃自动恢复（M1b 实现）",
  ],
  units: [{
    unit_id: "unit-a", name: "Booking Service", kind: "maven_service", root_path: "services/booking",
    module_inventory: [{
      module_id: "booking", path: "service", build_file: "pom.xml",
      source_ref: artifact("Booking.java:42", "b"),
    }],
  }],
  trials: [{
    trial_id: "z-first", mode: "serial_baseline", status: "passed", seed: 0, assertions_passed: true,
    fixture_digest: sha("c"),
  }, {
    trial_id: "a-second", mode: "parallel_trial", status: "failed", seed: -23, assertions_passed: false,
    fixture_digest: sha("c"), artifact_refs: [artifact("trial-trace.jsonl", "d")],
  }],
  candidates: [{
    candidate_id: "race-1", claim: "Lost update",
    source_refs: [artifact("Booking.java:42", "b")], evidence_refs: [artifact("rapid.json", "e")],
  }],
  reviews: [{
    review_id: "review-1", candidate_id: "race-1", review_session: "review-session",
    verdict: "evidence_insufficient", rationale: "Missing control run",
    source_refs: [artifact("Booking.java:42", "b")],
  }],
};

function section(output, format, title, nextTitle) {
  const heading = (name) => format === "markdown" ? `## ${name}\n` : `<h2>${name}</h2>\n`;
  const start = output.indexOf(heading(title));
  const end = nextTitle ? output.indexOf(heading(nextTitle), start + 1) : output.length;
  assert.ok(start >= 0 && end > start, `Expected a ${title} section`);
  return output.slice(start, end);
}

for (const format of ["markdown", "html"]) {
  const field = (label, ...values) => format === "markdown"
    ? `- ${label}: ${values.map((value) => `\`${value}\``).join(" · ")}`
    : `<li>${label}: ${values.map((value) => `<code>${value}</code>`).join(" · ")}</li>`;

  test(`${format} preserves the persisted outcome and evidence associations`, () => {
    const output = renderWorkflowReport(portableReport, format);
    assert.ok(output.includes(field("Snapshot SHA-256 (recorded)", sha("a"))));
    assert.ok(output.includes(field("Verdict", "partial")));
    assert.ok(output.includes(field("Java 8 runtime evidence", false)));

    const gaps = section(output, format, "Evidence gaps", "Cleanup");
    for (const gap of portableReport.gaps) assert.ok(gaps.includes(field("Gap", gap)));
    const cleanup = section(output, format, "Cleanup", "Analysis units");
    assert.ok(cleanup.includes(field("State", "cleanup_pending")));
    assert.ok(!cleanup.includes("partial"));

    const units = section(output, format, "Analysis units", "Trials");
    assert.ok(units.includes(field("Unit ID", "unit-a")));
    assert.ok(units.includes(field("Build file", "pom.xml")));
    assert.ok(units.includes(field("Module source (ref / SHA-256)", "Booking.java:42", sha("b"))));

    const trials = section(output, format, "Trials", "Candidates");
    const first = trials.indexOf(field("Trial ID", "z-first"));
    const second = trials.indexOf(field("Trial ID", "a-second"));
    assert.ok(first >= 0 && second > first);
    assert.ok(trials.slice(first, second).includes(field("Status", "passed")));
    for (const line of [
      field("Status", "failed"), field("Mode", "parallel_trial"), field("Seed", -23),
      field("Assertions passed", false), field("Fixture SHA-256", sha("c")),
      field("Trial artifact (ref / SHA-256)", "trial-trace.jsonl", sha("d")),
    ]) assert.ok(trials.slice(second).includes(line), line);

    const candidates = section(output, format, "Candidates", "Reviews");
    assert.ok(candidates.includes(field("Claim", "Lost update")));
    assert.ok(candidates.includes(field("Candidate source (ref / SHA-256)", "Booking.java:42", sha("b"))));
    assert.ok(candidates.includes(field("Candidate evidence (ref / SHA-256)", "rapid.json", sha("e"))));
    const reviews = section(output, format, "Reviews", "Budget");
    assert.ok(reviews.includes(field("Candidate ID", "race-1")));
    assert.ok(reviews.includes(field("Review verdict", "evidence_insufficient")));
    assert.ok(reviews.includes(field("Rationale", "Missing control run")));
    assert.ok(reviews.includes(field("Review source (ref / SHA-256)", "Booking.java:42", sha("b"))));
    assert.ok(output.includes(field("Requests used / limit", 2, 8)));
    assert.ok(output.includes(field("Tokens used / limit", 13, 100)));
    assert.ok(!output.includes("private-store"));
    assert.equal(renderWorkflowReport(JSON.parse(JSON.stringify(portableReport)), format), output);
  });

  test(`${format} distinguishes verdicts and reports missing sections plainly`, () => {
    for (const verdict of ["confirmed", "not_reproduced", "inconclusive", "partial", "blocked"]) {
      const output = renderWorkflowReport({ ...minimalReport, verdict }, format);
      assert.ok(output.includes(field("Verdict", verdict)));
      assert.ok(output.includes(field("State", "done")));
      assert.ok(output.includes(field("Java 8 runtime evidence", true)));
      for (const title of ["Evidence gaps", "Analysis units", "Trials", "Candidates", "Reviews"]) {
        const empty = format === "markdown"
          ? `## ${title}\n\nNone recorded.` : `<h2>${title}</h2>\n<p>None recorded.</p>`;
        assert.ok(output.includes(empty));
      }
      assert.ok(!output.includes("M1a"));
    }
  });

  test(`${format} does not present a rounded browser number as an exact seed`, () => {
    const report = { ...minimalReport, trials: [{
      ...portableReport.trials[0], seed: JSON.parse("9007199254740993"),
    }] };
    const output = renderWorkflowReport(report, format);
    assert.ok(output.includes(field("Seed", "Exact value unavailable (outside safe integer range).")));
    assert.doesNotMatch(output, /900719925474099[23]/);
  });
}

const hostile = "</code><img src=x onerror=alert(1)> & \"quote\" 'quote'\r\n## injected\n```` ![x](https://outside.invalid)";
const unsafeReport = { ...minimalReport, gaps: [hostile], candidates: [{
  candidate_id: "candidate", claim: "https://outside.invalid/a",
  evidence_refs: [{ ...artifact("../<svg onload=alert(1)>", "f"), path: "file:///private/secret" }],
}] };

test("Markdown confines markup, autolinks and line breaks to literal code spans", () => {
  const output = renderWorkflowReport(unsafeReport, "markdown");
  assert.ok(output.includes(`- Gap: \`\`\`\`\` ${hostile.replace("\r\n", "\\r\\n").replace("\n", "\\n")} \`\`\`\`\`\n`));
  assert.ok(output.includes("- Claim: `https://outside.invalid/a`\n"));
  assert.ok(!output.includes("\n## injected"));
  assert.ok(!output.includes("file:///private/secret"));
});

test("HTML contains escaped text and no active elements or external references", () => {
  const output = renderWorkflowReport(unsafeReport, "html");
  assert.ok(output.startsWith("<!doctype html>\n"));
  assert.ok(output.includes('<meta charset="utf-8">'));
  assert.ok(output.includes("default-src 'none'"));
  assert.ok(output.includes("&lt;/code&gt;&lt;img src=x onerror=alert(1)&gt; &amp; &quot;quote&quot; &#39;quote&#39;\\r\\n## injected"));
  assert.ok(output.includes("<code>https://outside.invalid/a</code>"));
  assert.ok(output.includes("<code>../&lt;svg onload=alert(1)&gt;</code>"));
  assert.doesNotMatch(output, /<(?:a|script|img|svg|iframe|link)\b|file:\/\/\//i);
  assert.ok(output.endsWith("</html>\n"));
});
