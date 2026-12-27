import assert from "node:assert/strict";
import { appendFile, readFile, writeFile } from "node:fs/promises";
import { text } from "node:stream/consumers";
import { chromium } from "../node_modules/.workbench-smoke/node_modules/playwright-core/index.mjs";

const fixture = JSON.parse(await text(process.stdin));
const root = new URL("/", fixture.bootstrap).href;
const bootstrapCode = new URL(fixture.bootstrap).searchParams.get("code");
const workflow = "/api/workflow";
const browser = await chromium.launch({ channel: process.env.WORKBENCH_BROWSER_CHANNEL ?? "chrome", timeout: 10000 });
const context = await browser.newContext({ baseURL: root });
context.setDefaultTimeout(7000);
const page = await context.newPage();

class Workbench {
  button(name) { return page.getByRole("button", { name, exact: true }); }
  visible(value) { return page.getByText(value, { exact: typeof value === "string" }).waitFor(); }
  async plan() {
    await page.getByRole("navigation", { name: "工作台页面" }).getByRole("button", { name: "计划", exact: true }).click();
    await page.getByRole("heading", { level: 1, name: "分析计划" }).waitFor();
  }
  async preview(label = "预览 M1a 计划") {
    const [response] = await Promise.all([page.waitForResponse((item) => new URL(item.url()).pathname === `${workflow}/plan`),
      this.button(label).click()]);
    assert.equal(response.status(), 200);
    const preview = await response.json();
    await this.visible(preview.plan_digest);
    return preview;
  }
}

const workbench = new Workbench();
const approvals = [], starts = [], posts = [], requestUrls = [], logs = [], pageErrors = [];
let deferFirstApproval = true;
let retryRun;
let csrf;
page.on("request", (request) => {
  requestUrls.push(request.url(), request.headers().referer ?? "");
  if (request.method() === "POST") posts.push(request);
});
page.on("console", (message) => logs.push(message.text()));
page.on("pageerror", (error) => pageErrors.push(error.name));
await page.route(`**${workflow}/approvals`, async (route) => {
  if (route.request().method() !== "POST") return route.continue();
  const response = await route.fetch({ maxRedirects: 0 });
  approvals.push({ body: route.request().postDataJSON(), result: await response.json(), status: response.status() });
  if (!deferFirstApproval) return route.fulfill({ response });
  deferFirstApproval = false;
  return route.abort("failed"); // The ledger committed; the browser did not get the response.
});
await page.route(`**${workflow}/runs/*/start`, async (route) => {
  const path = new URL(route.request().url()).pathname;
  const entry = { path, body: route.request().postDataJSON() };
  starts.push(entry);
  const current = starts.filter((start) => start.path === path).length;
  if (retryRun && path.includes(retryRun) && current === 1) {
    return route.fulfill({ status: 409, json: { detail: "run_busy" } });
  }
  const response = await route.fetch({ maxRedirects: 0 });
  entry.result = await response.json();
  if (retryRun && path.includes(retryRun) && current === 2) return route.abort("failed");
  return route.fulfill({ response });
});

try {
  await page.goto(fixture.bootstrap);
  await workbench.visible("read_only");
  await workbench.visible("受管 M1a 已启用");
  csrf = (await (await context.request.get("/api/session")).json()).csrf_token;
  await workbench.button("查看受管 M1a 计划入口 →").click();
  const managed = page.getByRole("heading", { name: "受管 M1a", exact: true }).locator("..");
  await managed.getByText(fixture.root, { exact: true }).waitFor();
  await managed.getByText("group-buy-market", { exact: true }).waitFor();
  assert.equal(posts.length, 0, "Opening the managed page must not preview or write");

  const ddl = await readFile(fixture.schema);
  await writeFile(fixture.schema, "changed fixture");
  const blocked = await workbench.preview();
  assert.deepEqual(blocked.plan.blockers, ["schema_drift"]);
  await workbench.visible(/计划有阻塞项/);
  assert(await workbench.button("批准此计划").isDisabled());
  assert.equal(await workbench.button("启动已批准的 M1a Run").count(), 0);
  await writeFile(fixture.schema, ddl);

  const preview = await workbench.preview("重新预览 M1a 计划");
  await workbench.visible("Apply the fixed overlay and add MARK probes to a copy.");
  await workbench.visible("infra/lab/compose.yaml");
  await workbench.visible("完整计划（模块、环境、场景与插桩核对）");
  await page.getByText("完整计划（模块、环境、场景与插桩核对）", { exact: true }).click();
  const planDump = page.locator("pre").filter({ hasText: '"single-entry-m1a"' });
  assert.deepEqual(JSON.parse(await planDump.innerText()), preview.plan);
  assert.equal(approvals.length, 0);
  await workbench.button("批准此计划").click();
  await workbench.button("重试批准此计划").click();
  await workbench.visible("计划已批准。启动后由 Core 执行上面列出的操作。");
  assert.equal(approvals.length, 2);
  assert(approvals.every(({ status }) => status === 200));
  assert.deepEqual(approvals[0].body, approvals[1].body);
  assert.deepEqual(Object.keys(approvals[0].body).sort(), ["plan_digest", "request_id"]);
  assert.equal(approvals[0].body.plan_digest, preview.plan_digest);
  assert.match(approvals[0].body.request_id, /^[0-9a-f]{32}$/);
  assert.deepEqual(approvals[0].result, approvals[1].result);
  assert.equal(starts.length, 0, "Approval must not dispatch a run");

  await appendFile(fixture.pom, "\n<!-- source changed after approval -->\n");
  await workbench.button("启动已批准的 M1a Run").click();
  await workbench.visible(/stale_plan.*重新预览并审批/);
  assert(await workbench.button("重试启动请求").isDisabled());
  const updated = await workbench.preview("重新预览 M1a 计划");
  assert.notEqual(updated.plan_digest, preview.plan_digest);
  await workbench.button("批准此计划").click();
  await workbench.visible("计划已批准。启动后由 Core 执行上面列出的操作。");
  assert.equal(approvals.length, 3);
  retryRun = approvals[2].result.run_id;

  // A saved server approval can be reviewed again after reload, without sending a new approval.
  await page.reload();
  await page.clock.setFixedTime(new Date(Date.parse(approvals[2].result.expires_at) + 1000));
  await workbench.plan();
  await workbench.button("查看审批计划").click();
  await workbench.visible("审批已失效。请重新预览并审批。");
  assert(await workbench.button("启动已批准的 M1a Run").isDisabled());
  assert.equal(starts.length, 1, "An expired approval must not dispatch a start request");
  await page.clock.setFixedTime(new Date());
  await page.reload();
  await workbench.plan();
  await workbench.button("查看审批计划").click();
  await workbench.visible(updated.plan_digest);
  await workbench.button("启动已批准的 M1a Run").click();
  await workbench.visible(/run_busy/);
  await workbench.button("重试启动请求").click();
  await workbench.visible(/启动结果未确认/);
  assert(await workbench.button("重新预览 M1a 计划").isDisabled());
  await workbench.button("重试启动请求").click();
  await page.getByRole("heading", { level: 1, name: "Run 实时记录" }).waitFor();
  assert.equal(await page.getByLabel("已有 Run ID").inputValue(), retryRun);
  await workbench.button("刷新当前 Run").waitFor();
  assert.equal(approvals.length, 3);
  assert.equal(starts.length, 4);
  const [, busy, lost, replay] = starts;
  assert.deepEqual(busy.body, lost.body);
  assert.deepEqual(lost.body, replay.body);
  assert.equal(lost.path, `${workflow}/runs/${retryRun}/start`);
  assert.deepEqual(Object.keys(lost.body).sort(), ["approval_id", "plan_digest", "request_id"]);
  assert(lost.body.approval_id === approvals[2].result.approval_id);
  assert.equal(lost.body.plan_digest, updated.plan_digest);
  assert.match(lost.body.request_id, /^[0-9a-f]{32}$/);
  assert(lost.body.request_id !== approvals[2].body.request_id);
  assert.deepEqual(lost.result, { run_id: retryRun, replayed: false });
  assert.deepEqual(replay.result, { run_id: retryRun, replayed: true });

  for (const control of ["请求暂停", "请求恢复", "取消并请求清理", "协调恢复", "提交审批"]) {
    await workbench.button(control).waitFor();
    assert(await workbench.button(control).isDisabled());
  }
  for (const post of posts) {
    const path = new URL(post.url()).pathname;
    assert([`${workflow}/plan`, `${workflow}/approvals`, ...starts.map((start) => start.path)].includes(path));
    assert(post.headers()["x-csrf-token"] === csrf, "The write did not use the same-origin CSRF header");
    if (path === `${workflow}/plan`) assert.deepEqual(post.postDataJSON(), { unit_id: "group-buy-market" });
  }
  assert.equal(page.url(), root);
  const browserData = await page.evaluate(() => ({ html: document.documentElement.innerHTML,
    storage: [Object.keys(localStorage), Object.keys(sessionStorage)], history: history.state, referrer: document.referrer }));
  assert.deepEqual(browserData.storage, [[], []]);
  const secrets = [bootstrapCode, csrf, "fixture-private-credential", "private-jvm-flag",
    ...approvals.flatMap(({ body, result }) => [body.request_id, result.approval_id]), ...starts.map(({ body }) => body.request_id)];
  const surfaces = JSON.stringify([browserData, logs, requestUrls.filter((url) => url !== fixture.bootstrap)]);
  assert(secrets.every((secret) => !surfaces.includes(secret)), "A credential or request identifier leaked into a browser surface");
  assert.deepEqual(pageErrors, []);
  console.log("PASS: fixed preview, blockers, separate approval/start, stale source, saved approval, same-key replays, and automatic Run opening.");
} catch (error) {
  if (process.env.WORKBENCH_SCREENSHOT) await page.screenshot({ path: process.env.WORKBENCH_SCREENSHOT }).catch(() => {});
  let diagnostic = String(error.stack ?? error);
  for (const secret of [bootstrapCode, csrf, ...approvals.map(({ result }) => result.approval_id)].filter(Boolean)) {
    diagnostic = diagnostic.replaceAll(secret, "[redacted]");
  }
  console.error(diagnostic);
  process.exitCode = 1;
} finally {
  await browser.close();
}
