import assert from "node:assert/strict";
import { text } from "node:stream/consumers";
import { chromium } from "../node_modules/.workbench-smoke/node_modules/playwright-core/index.mjs";

class Workbench {
  constructor(page) {
    this.page = page;
    this.nav = page.getByRole("navigation", { name: "工作台页面" });
  }

  async show(tab, heading) {
    await this.nav.getByRole("button", { name: tab, exact: true }).click();
    await this.page.getByRole("heading", { level: 1, name: heading }).waitFor();
  }

  button(name) {
    return this.page.getByRole("button", { name, exact: true });
  }

  visible(text) {
    return this.page.getByText(text, { exact: typeof text === "string" }).waitFor();
  }

  section(heading) {
    return this.page.getByRole("heading", { name: heading, exact: true }).locator("..");
  }
}

const fixture = JSON.parse(await text(process.stdin));
const { bootstrap, run, task, project, evidence, evidenceSha, foreignSha, gap, cleanupId } = fixture;
const root = new URL("/", bootstrap).href;
const code = new URL(bootstrap).searchParams.get("code");
const runPath = `/api/runs/${run}`;
const eventsPath = `${runPath}/events`;
const channel = process.env.WORKBENCH_BROWSER_CHANNEL ?? "chrome";
const browser = await chromium.launch({ channel, timeout: 10000 });
const context = await browser.newContext({ baseURL: root });
context.setDefaultTimeout(7000);
const page = await context.newPage();
const workbench = new Workbench(page);
const requests = [];
const pageErrors = [];
page.on("request", (request) => requests.push(request));
page.on("pageerror", (error) => pageErrors.push(error.name));

async function noBrowserSecrets(csrf, sessionCookie) {
  assert.equal(page.url(), root);
  const browserState = await page.evaluate(() => ({
    dom: document.documentElement.innerHTML,
    referrer: document.referrer,
    cookie: document.cookie,
    sessionKeys: Object.keys(sessionStorage),
  }));
  const { origins, cookies } = await context.storageState({ indexedDB: true });
  const secrets = [code, csrf, sessionCookie.value, fixture.private];
  assert(!secrets.some((secret) => JSON.stringify(browserState).includes(secret)),
    "Bootstrap, session, CSRF or ledger data leaked into the document");
  assert.equal(browserState.sessionKeys.length, 0, "sessionStorage must stay empty");
  assert.deepEqual(origins.map(({ origin }) => origin), [], "No localStorage or IndexedDB entries");
  assert.deepEqual(cookies.map(({ name }) => name), ["concuragent_session"]);
  assert.deepEqual(await page.evaluate(() => caches.keys()), [], "No Cache Storage entries");
  for (const request of requests) {
    if (request.url() === bootstrap) continue;
    const referrer = request.headers().referer ?? "";
    assert(new URL(request.url()).origin === new URL(root).origin, "Unexpected off-origin request");
    assert(!secrets.some((secret) => request.url().includes(secret) || referrer.includes(secret)),
      "A browser request URL or referrer exposed private data");
  }
  assert.equal(requests.filter((request) => request.url() === bootstrap).length, 1);
}

async function cursorBatch(cursor, { nonempty = false } = {}) {
  while (true) {
    const response = await page.waitForResponse((item) => {
      const url = new URL(item.url());
      return url.pathname === eventsPath && url.searchParams.get("after_seq") === String(cursor);
    });
    assert.equal(response.status(), 200);
    assert.match(response.headers()["content-type"], /^text\/event-stream/);
    const ids = [...(await response.text()).matchAll(/^id: (\d+)$/gm)].map((match) => Number(match[1]));
    if (!nonempty || ids.length) return ids;
  }
}

try {
  // An unbootstrapped browser can see the shell, but cannot read Core's session or a Run.
  await page.goto(root);
  await workbench.visible(/BFF 未授权此浏览器/);
  await workbench.visible("连接本机服务后可开始分析。");
  assert.equal(requests.filter((item) => new URL(item.url()).pathname.startsWith("/api/workflow/")).length, 0);
  assert.equal(await workbench.button("开始分析").count(), 0);
  assert.equal((await context.request.get(runPath)).status(), 401);

  const app = await page.goto(bootstrap);
  assert.equal(app.status(), 200);
  const redirect = await app.request().redirectedFrom().response();
  assert.equal(redirect.status(), 303);
  assert.equal(redirect.headers().location, "/");
  assert.equal(redirect.headers()["referrer-policy"], "no-referrer");
  assert.equal(redirect.headers()["cache-control"], "no-store");
  await workbench.visible("本机服务已连接");
  const fresh = await browser.newContext({ baseURL: root });
  try {
    const reuse = await fresh.request.get(bootstrap, { maxRedirects: 0 });
    assert.equal(reuse.status(), 401);
    assert.deepEqual(await reuse.json(), { detail: "invalid_bootstrap" });
    assert.equal((await fresh.request.get("/api/session")).status(), 401);
    assert.deepEqual(await fresh.cookies(), []);
  } finally {
    await fresh.close();
  }
  await page.goBack();
  assert.equal(page.url(), root, "Back history retained the bootstrap query");
  await page.reload();
  await workbench.visible("本机服务已连接");
  const [cookie] = await context.cookies(new URL("/api/session", root).href);
  assert(cookie?.httpOnly && cookie.sameSite === "Strict" && cookie.path === "/api");
  const request = (path) => context.request.get(path);
  const session = await (await request("/api/session")).json();
  assert.equal(session.mode, "read_only");
  assert(Boolean(session.csrf_token), "Session did not have a CSRF token");
  await noBrowserSecrets(session.csrf_token, cookie);
  console.log("PASS: unauthenticated reads denied; bootstrap redirects once, with clean history and HttpOnly session.");

  await workbench.visible(/本机服务未开放新建分析/);
  assert.equal(await workbench.button("开始分析").count(), 0);
  assert.equal(await page.getByRole("heading", { name: "本地项目预检" }).count(), 0);
  await page.getByText("查看项目与计划详情", { exact: true }).click();
  await page.getByLabel("本地绝对路径").fill(project);
  await workbench.button("读取预检").click();
  await workbench.section("最近一次预检 · BFF 返回").getByText(project, { exact: true }).waitFor();
  await workbench.visible("17 / 未识别");
  await workbench.visible("1 / 0 / 0");
  await workbench.button("查看计划与清单 →").click();
  await workbench.visible(/此处展示固定计划，不代表任一步已执行/);
  assert.equal(await workbench.section("11 步工作流").getByRole("listitem").count(), 11);
  await workbench.section("模型预算硬闸门").waitFor();
  await workbench.section("JDK 配置矩阵").waitFor();

  await workbench.show("历史报告", "历史报告");
  const [firstBatch] = await Promise.all([cursorBatch(0), workbench.button(`打开 Run ${run}`).click()]);
  assert.deepEqual(firstBatch, [1, 2]);
  await workbench.section("分析单元与模块").getByRole("row", { name: new RegExp(task) }).waitFor();
  await workbench.visible("报告尚未生成。生成后会在这里显示。");
  await page.getByText("查看运行详情", { exact: true }).click();
  await workbench.visible("after_seq=2");
  const timeline = page.getByRole("region", { name: "M1a 工作流时间线" });
  await timeline.getByText(/未找到 M1a 单入口证据/).waitFor();
  await timeline.getByText("待清理", { exact: true }).waitFor();
  assert.equal(await timeline.getByRole("listitem").filter({ hasText: "串行基线" }).count(), 0);
  const live = workbench.section("工作流事件");
  await live.getByRole("row", { name: /inventory_read/ }).waitFor();
  await live.getByRole("row", { name: /cleanup_receipt/ }).waitFor();
  for (const control of ["请求暂停", "请求恢复", "取消并请求清理", "协调恢复", "提交审批"]) {
    assert.equal(await workbench.button(control).count(), 0, `${control} must be absent`);
  }
  assert.equal(await page.getByLabel("审批哈希").count(), 0);

  assert.deepEqual(await cursorBatch(2), [], "The persisted tail must be empty before publication");
  const tail = cursorBatch(2, { nonempty: true });
  console.log("append-report-event"); // The Python fixture commits exactly one event now.
  assert.deepEqual(await tail, [3], "The browser must resume after 2, with only the new event");
  await workbench.visible("after_seq=3");
  await live.getByRole("row", { name: /report_persisted/ }).waitFor();
  assert.deepEqual(await live.locator("tbody td:first-child").allTextContents(), ["3", "2", "1"]);
  assert.deepEqual(await cursorBatch(3), []);
  assert.equal(await live.getByText(/事件的序号存在缺口/).count(), 0);
  console.log("PASS: Projects metadata and Plan inventory; real SSE batches replay 1,2 → 3 with no duplicate or gap.");

  const report = workbench.section("分析结果");
  await report.getByText("partial", { exact: true }).waitFor();
  await report.getByText("结果不完整", { exact: true }).waitFor();
  const [download] = await Promise.all([page.waitForEvent("download"), workbench.button("下载 Markdown").click()]);
  assert.equal(download.suggestedFilename(), "workflow-report.md");
  assert.equal(await download.failure(), null);
  await report.getByText("查看报告详情与回执", { exact: true }).click();
  await report.getByText("java8_runtime_evidence=false", { exact: true }).waitFor();
  await report.getByText(gap, { exact: true }).waitFor();
  await report.getByText(cleanupId, { exact: true }).waitFor();
  assert.match(await report.getByText(cleanupId, { exact: true }).locator("..").innerText(), /cleanup pending/);
  assert.equal(await report.getByText("confirmed", { exact: true }).count(), 0);
  await page.getByText("查看证据与工件", { exact: true }).click();
  await workbench.button("查看清单").waitFor();
  await page.getByRole("row", { name: /fixture-evidence\.txt/ })
    .getByRole("button", { name: "查看", exact: true }).click();
  await workbench.visible(evidence);
  assert.equal(await page.getByLabel("Run 工件 SHA-256").inputValue(), evidenceSha);
  assert.equal(await workbench.button("标记已重读").count(), 0);
  assert.equal(await page.getByLabel("独立复核会话 ID").count(), 0);
  assert.equal(await workbench.button("提交独立复核").count(), 0);
  await page.getByLabel("Run 工件 SHA-256").fill("0".repeat(64));
  await workbench.button("打开证据").click();
  await workbench.visible(/BFF 404 · artifact_not_found/);
  assert.equal(await page.getByText(evidence, { exact: true }).count(), 0, "Old evidence remained visible");
  console.log("PASS: report absent before commit; partial verdict, evidence gap, Java 8 limit, cleanup receipt and SHA viewer after commit.");

  // The only UI POST is metadata inspection. Then probe the read-only server with valid CSRF.
  assert.deepEqual(requests.filter((item) => !["GET", "HEAD"].includes(item.method()))
    .map((item) => [item.method(), new URL(item.url()).pathname]), [["POST", "/api/projects/inspect"]]);
  const read = await request(runPath);
  assert.equal(read.status(), 200);
  assert(!(await read.text()).includes(fixture.private), "Run API exposed private ledger fields");
  assert.equal((await context.request.get("/api/runs")).status(), 200);
  const listing = await (await request("/api/runs?limit=1")).json();
  assert.equal(listing.runs.length, 1);
  assert(!JSON.stringify(listing).includes(fixture.private), "Run list exposed private ledger fields");
  for (const path of ["/bff.json", "/state.sqlite3", `${runPath}/artifacts/${foreignSha}`]) {
    assert.equal((await request(path)).status(), 404, `${path} must not expose private data`);
  }
  assert.equal((await request(`/api/runs/other-run/artifacts/${foreignSha}`)).status(), 200);
  const probes = ["pause", "resume", "cancel", "reconcile", `approvals/${evidenceSha}`, "reviews"];
  for (const action of probes) {
    const denied = await context.request.post(new URL(`${runPath}/${action}`, root).href, {
      headers: { "X-CSRF-Token": session.csrf_token }, data: { request_key: "read-only-smoke" },
    });
    assert.equal(denied.status(), 404, `Control route ${action} must be absent`);
  }
  await noBrowserSecrets(session.csrf_token, cookie);
  assert.deepEqual(pageErrors, []);
  console.log("PASS: controls and review hidden in read-only mode, no persisted browser data, private files and cross-Run artifact denied, mutation routes absent.");
} catch (error) {
  if (process.env.WORKBENCH_SCREENSHOT) {
    await page.screenshot({ path: process.env.WORKBENCH_SCREENSHOT }).catch(() => {});
  }
  // Playwright may include the bootstrap URL in a navigation error.
  console.error(String(error.stack ?? error).replaceAll(code, "[bootstrap redacted]"));
  process.exitCode = 1;
} finally {
  await browser.close();
}
