import assert from "node:assert/strict";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

test("the Environment panel separates receipt outcomes, missing records, and safe references", async (t) => {
  const vite = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)), configFile: false, appType: "custom",
    optimizeDeps: { noDiscovery: true, include: [] },
    server: { middlewareMode: true, watch: null, ws: false },
  });
  t.after(() => vite.close());
  const { EnvironmentPanel, EnvironmentReceipts } = await vite.ssrLoadModule("/src/components/EnvironmentPanel.tsx");
  const render = (component, props) => renderToStaticMarkup(createElement(component, props));
  const noReceipts = { run_id: "run", environment_bootstrap: [], cleanup: [] };
  const empty = render(EnvironmentReceipts, { snapshot: noReceipts });
  assert.match(empty, /暂无已保存的环境准备与验证回执。/);
  assert.match(empty, /暂无已保存的清理回执。/);
  assert.match(render(EnvironmentPanel, { runId: "run", connected: false }), /离线预览/);
  assert.match(render(EnvironmentPanel, { runId: "", connected: true }), /打开已有 Run/);
  assert.match(render(EnvironmentPanel, { runId: "run", connected: true }), /正在读取已保存的环境与清理回执/);

  const secret = "redis://user:secret@private-host";
  const input = "a".repeat(64), result = "b".repeat(64);
  const receipt = (kind, state, id, result_ref = null) => ({
    run_id: "run", task_id: secret, op_id: id.repeat(32), kind, state, input_hash: input,
    result_ref, started_at: "2026-12-26 00:00:00", finished_at: null,
  });
  const html = render(EnvironmentReceipts, { snapshot: {
    ...noReceipts,
    environment_bootstrap: [
      { ...receipt("environment_bootstrap", "done", "1", result), finished_at: "2026-12-26 00:00:05" },
      receipt("environment_bootstrap", "running", "2"),
    ],
    cleanup: [receipt("cleanup", "unknown", "3", secret), receipt("cleanup", "cleanup_pending", "4")],
  } });
  for (const text of [input, result, "1".repeat(32), "回执记录为执行中", "结果未知", "待清理", "未记录", "引用格式不受支持"]) {
    assert.ok(html.includes(text), `missing ${text}`);
  }
  assert.equal((html.match(/历史已确认/g) ?? []).length, 1);
  assert.doesNotMatch(html, /暂无已保存的|redis:\/\/|secret|private-host|href=/);
});
