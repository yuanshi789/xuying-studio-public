/**
 * Real Dashboard smoke test with a local, fail-closed API server.
 * No model calls, production credentials, package changes, or real video assets.
 *
 * PLAYWRIGHT_MODULE=/path/to/playwright/index.js \
 * PLAYWRIGHT_BROWSERS_PATH=/temporary/browser/cache node tools/test_multi_upload_browser.mjs
 */
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { mkdtemp, mkdir, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";
import { spawn } from "node:child_process";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const repo = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const web = resolve(process.env.MULTI_UPLOAD_TEST_WEB_ROOT || join(repo, "ai-fusion-video-web"));
const output = resolve(process.env.MULTI_UPLOAD_TEST_OUTPUT || join(repo, "data/independent-audits/multi-upload-browser-20261022"));
const port = Number(process.env.MULTI_UPLOAD_TEST_PORT || 3191);
const apiPort = Number(process.env.MULTI_UPLOAD_TEST_API_PORT || 3192);
const origin = `http://127.0.0.1:${port}`;
const stamp = "2026-10-22T02:00:00Z";
const events = [];
const unexpected = [];
const checks = [];
const consoleErrors = [];
const pageErrors = [];
const blockedExternal = [];
const projects = [];
const jobs = new Map();
const pending = new Map();
const decisions = new Map();
const pendingDrafts = new Map();
const abortedRequests = [];
let expireAuth = false;
let currentUser;
let nextProjectId = 700;
let browser;
let page;
let next;
let nextLog = "";
let scratch;

const model = {
  id: 1, name: "本地模拟模型", code: "mock-vision", modelType: 1, status: 1,
  multimodalInputTypes: ["image"], multimodalInputTransports: { image: ["base64"] },
};
const user = { id: 1001, username: "browser-test", nickname: "本地测试", roles: ["admin"] };
currentUser = user;
const clone = (value) => JSON.parse(JSON.stringify(value));
const key = (title, episode) => `${title}:${episode}`;
const projectFor = (id) => projects.find((project) => project.id === Number(id));
const titleFor = (job) => projectFor(job.projectId)?.name;
const visibleProjects = () => projects.filter((project) => project.ownerId === currentUser.id);
const rows = () => visibleProjects().map((project) => ({
  projectId: project.id,
  original: [...jobs.values()].find((job) => job.projectId === project.id) || null,
  replacement: null, replacementFile: null,
}));
const respond = (res, data, status = 200, message = "") => {
  if (res.destroyed || res.writableEnded) return;
  res.writeHead(status, { "Content-Type": "application/json" });
  res.end(JSON.stringify({ code: status === 200 ? 0 : 1, data, message, msg: message }));
};
const mark = (name, detail = {}) => { checks.push({ name, ...detail }); console.log(name); };
const waitFor = async (condition, description, timeout = 20000) => {
  const start = Date.now();
  while (!(await condition())) {
    if (Date.now() - start > timeout) throw new Error(`等待超时：${description}`);
    await new Promise((done) => setTimeout(done, 50));
  }
};

function uploaded(job, episode, body, req) {
  const boundary = String(req.headers["content-type"]).match(/boundary=(.+)/)?.[1];
  const text = body.toString("utf8");
  const name = text.match(/filename="([^"]+)"/)?.[1];
  const headerEnd = body.indexOf("\r\n\r\n");
  const contentEnd = body.lastIndexOf(`\r\n--${boundary}`);
  assert.ok(name && headerEnd > 0 && contentEnd > headerEnd, "multipart file must be present");
  const size = contentEnd - headerEnd - 4;
  assert.equal(name, `${episode}.mp4`, "multipart filename must equal File.name and exclude the directory");
  job.uploadedEpisodes = [...new Set([...job.uploadedEpisodes, episode])].sort((a, b) => a - b);
  job.uploadedVideos = job.uploadedVideos.filter((item) => item.episode !== episode);
  job.uploadedVideos.push({ episode, name, size });
  if (job.expectedEpisodes.every((number) => job.uploadedEpisodes.includes(number))) {
    job.status = "queued";
    job.progress = "排队中";
  }
  return { multipartFilename: name, size };
}

const api = createServer(async (req, res) => {
  try {
    const path = new URL(req.url, "http://mock.invalid").pathname;
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    const body = Buffer.concat(chunks);
    const method = req.method;
    events.push({ method, path, at: Date.now(), userId: currentUser.id });
    if (path === "/api/system/init/status") return respond(res, { initialized: true, allowRegister: false });
    if (method === "POST" && path === "/api/auth/login") {
      currentUser = { ...user, id: 1002, username: "second-test-user" };
      expireAuth = false;
      return respond(res, { accessToken: "second-test-only", refreshToken: "second-test-only", userId: currentUser.id, username: currentUser.username, nickname: currentUser.nickname });
    }
    if (expireAuth) return respond(res, null, 401, "模拟登录过期");
    if (method === "GET" && path === "/api/project/list") return respond(res, visibleProjects());
    if (method === "GET" && path === "/api/outline/workflow/capabilities") return respond(res, { projectVideo:false, maxVideoBytes:104857600 });
    if (method === "GET" && path === "/api/outline/workflow/rows") return respond(res, rows());
    if (method === "GET" && path === "/api/ai/model/list-by-type") return respond(res, [model]);
    if (method === "GET" && /^\/api\/system\/config\/outline_(extract|replace)_model_id$/.test(path)) return respond(res, "1");
    if (method === "GET" && path === "/api/system/version") return respond(res, { updateAvailable: false });
    if (method === "GET" && path === "/api/ai/pipeline/running") return respond(res, []);
    if (method === "GET" && path === "/api/auth/user-info") return respond(res, currentUser);
    let match = path.match(/^\/api\/project\/(\d+)$/);
    if (method === "GET" && match) return respond(res, projectFor(match[1]));
    if (method === "POST" && path === "/api/project") {
      const { name } = JSON.parse(body);
      const project = {
        id: ++nextProjectId, name, description: "", coverUrl: null, scope: 1,
        ownerType: 1, ownerId: currentUser.id, status: 1, properties: null,
        artStyle: null, artStyleDescription: null, artStyleImagePrompt: null,
        artStyleImageUrl: null, createTime: stamp, updateTime: stamp,
      };
      projects.push(project);
      return respond(res, project);
    }
    match = path.match(/^\/api\/outline\/workflow\/projects\/(\d+)\/extractions$/);
    if (method === "POST" && match) {
      const projectId = Number(match[1]);
      const input = JSON.parse(body);
      assert.ok(projectFor(projectId), "job project must exist");
      assert.equal(input.modelId, model.id, "new jobs must use the selected extraction model");
      if (projectFor(projectId).name === "剧C") await new Promise((done) => pendingDrafts.set("剧C", done));
      assert.equal([...jobs.values()].filter((job) => job.projectId === projectId).length, 0, "one job per test project");
      const job = {
        id: `test-job-${projectId}`, projectId, kind: "original", status: "draft",
        progress: "等待上传", error: null, fileUrl: null, sourceJobId: null,
        updatedAt: stamp, executionModel: model.code, expectedEpisodes: input.episodes,
        uploadedEpisodes: [], uploadedVideos: [], result: null, mapping: null,
      };
      jobs.set(job.id, job);
      return respond(res, job);
    }
    match = path.match(/^\/api\/outline\/workflow\/jobs\/([^/]+)\/(preview|start|videos\/\d+)$/);
    if (match) {
      const job = jobs.get(match[1]);
      assert.ok(job, "job must exist");
      if (method === "GET" && match[2] === "preview") return respond(res, { job, episodes: [], unreadableEpisodes: [] });
      if (method === "POST" && match[2] === "start") {
        assert.deepEqual(job.uploadedEpisodes, job.expectedEpisodes, "start only after all uploads");
        job.status = "queued";
        return respond(res, job);
      }
      if (method === "POST" && match[2].startsWith("videos/")) {
        const episode = Number(match[2].split("/")[1]);
        const uploadKey = key(titleFor(job), episode);
        const event = events.at(-1);
        Object.assign(event, { title: titleFor(job), episode });
        assert.ok(job.expectedEpisodes.includes(episode), "episode belongs to this job");
        assert.ok(!job.uploadedEpisodes.includes(episode), "already acknowledged video must never be uploaded again");
        if (episode === 1 && !decisions.has(uploadKey)) {
          pending.set(uploadKey, true);
          await new Promise((done) => decisions.set(uploadKey, done));
        }
        const decision = decisions.get(uploadKey);
        if (decision?.save !== false) Object.assign(event, uploaded(job, episode, body, req));
        if (decision?.error) return respond(res, null, 500, decision.error);
        return respond(res, clone(job));
      }
    }
    match = path.match(/^\/api\/outline\/workflow\/jobs\/([^/]+)$/);
    if (method === "GET" && match && jobs.has(match[1])) return respond(res, jobs.get(match[1]));
    unexpected.push({ method, path });
    return respond(res, null, 500, `未模拟的接口：${method} ${path}`);
  } catch (error) {
    unexpected.push({ method: req.method, path: req.url, error: String(error) });
    respond(res, null, 500, String(error));
  }
});

function release(title, options = {}) {
  const uploadKey = key(title, 1);
  const resolvePending = decisions.get(uploadKey);
  assert.equal(typeof resolvePending, "function", `${title} must have an active pending upload`);
  decisions.set(uploadKey, options);
  pending.delete(uploadKey);
  resolvePending();
}

const card = (title) => page.getByRole("list", { name: "提取任务列表" }).getByRole("button").filter({ hasText: title });
async function choose(title) {
  await selectFolder(title);
  await page.getByLabel("项目名称", { exact: true }).fill(title);
  const start = page.getByRole("button", { name: "开始提取", exact: true });
  await start.waitFor({ state: "visible" });
  await waitFor(() => start.isEnabled(), `可开始 ${title}`);
  await start.click();
}
async function selectFolder(title) {
  const folder = join(scratch, title);
  await mkdir(folder, { recursive: true });
  for (const episode of [1, 2]) await writeFile(join(folder, `${episode}.mp4`), Buffer.alloc(32, episode));
  const input = page.getByLabel("全集视频文件夹", { exact: true });
  await waitFor(() => input.isEnabled(), "目录输入完成恢复并可用");
  await input.setInputFiles(folder);
  await page.getByText("mock-vision", { exact: true }).waitFor();
  await page.getByText("已选择 2 集", { exact: false }).waitFor();
}
async function another() {
  await page.getByRole("button", { name: /^(上传另一部|提取新剧|提取另一部剧)$/ }).first().click();
  await page.getByRole("button", { name: "选择视频文件夹", exact: true }).waitFor();
  assert.equal(await page.getByLabel("项目名称", { exact: true }).count(), 0);
}

let failure;
try {
  await mkdir(output, { recursive: true });
  scratch = await mkdtemp(join(tmpdir(), "multi-upload-fixtures-"));
  await new Promise((done, fail) => api.once("error", fail).listen(apiPort, "127.0.0.1", done));
  next = spawn(process.execPath, [join(web, "node_modules/next/dist/bin/next"), "dev", "--webpack", "--hostname", "127.0.0.1", "--port", String(port)], {
    cwd: web, env: { ...process.env, DEV_BACKEND_URL: `http://127.0.0.1:${apiPort}`, NEXT_TELEMETRY_DISABLED: "1" },
    stdio: ["ignore", "pipe", "pipe"],
  });
  next.stdout.on("data", (chunk) => { nextLog += chunk; });
  next.stderr.on("data", (chunk) => { nextLog += chunk; });
  await waitFor(() => nextLog.includes("Ready in") || next.exitCode !== null, "Next dev 启动", 90000);
  assert.equal(next.exitCode, null, nextLog);
  browser = await chromium.launch({ headless: true, executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH });
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, reducedMotion: "reduce", serviceWorkers: "block" });
  await context.addCookies([{ name: "auth-token", value: "local-test-only", url: origin }]);
  await context.addInitScript((mockUser) => {
    // Plain HTTP LAN deployments do not expose crypto.randomUUID.
    Object.defineProperty(Crypto.prototype, "randomUUID", { configurable: true, value: undefined });
    if (!sessionStorage.getItem("multi-upload-test-seeded")) {
      sessionStorage.setItem("multi-upload-test-seeded", "true");
      localStorage.setItem("auth-storage", JSON.stringify({
        state: { token: "local-test-only", refreshToken: "local-test-only", user: mockUser }, version: 0,
      }));
    }
  }, user);
  await context.route("**/*", (route) => {
    const url = new URL(route.request().url());
    if (url.pathname === "/runtime-config.js") return route.fulfill({ contentType: "application/javascript", body: "window.__FUSION_RUNTIME_CONFIG__={apiBaseUrl:''};" });
    if (["http:", "https:"].includes(url.protocol) && url.origin !== origin) {
      blockedExternal.push(url.origin + url.pathname);
      return route.abort("blockedbyclient");
    }
    return route.continue();
  });
  page = await context.newPage();
  page.on("dialog", (dialog) => dialog.accept());
  page.on("console", (message) => { if (message.type() === "error") consoleErrors.push(message.text()); });
  page.on("pageerror", (error) => pageErrors.push(error.message));
  page.on("requestfailed", (request) => {
    if (request.url().includes("/videos/")) abortedRequests.push(new URL(request.url()).pathname);
  });
  page.setDefaultTimeout(20000);
  await page.goto(`${origin}/dashboard`, { waitUntil: "domcontentloaded", timeout: 120000 });
  await page.getByRole("button", { name: "选择视频文件夹", exact: true }).waitFor({ timeout: 90000 });
  await choose("剧A");
  await waitFor(() => pending.has(key("剧A", 1)), "A 第一集上传");
  await another();
  await choose("剧B");
  await waitFor(() => pending.has(key("剧B", 1)), "A 未结束时 B 同时上传");
  assert.ok(pending.has(key("剧A", 1)));
  mark("A 上传未结束，B 已收到上传请求");
  await card("剧A").click();
  assert.equal(await page.getByLabel("项目名称", { exact: true }).inputValue(), "剧A");
  await page.getByText("已选择 2 集", { exact: false }).waitFor();
  await card("剧B").click();
  assert.equal(await page.getByLabel("项目名称", { exact: true }).inputValue(), "剧B");
  mark("切换会话保留剧名、2 集 File 引用及上传状态");
  await another();
  await choose("剧C");
  await waitFor(() => pendingDrafts.has("剧C"), "C 已创建项目但任务尚未返回");
  await page.getByText("查看全部项目", { exact: true }).click();
  const pendingProject = projects.find((project) => project.name === "剧C");
  const pendingDelete = page.getByRole("button", { name: "删除项目 剧C", exact: true });
  await pendingDelete.waitFor({ timeout: 90000 });
  assert.equal(await pendingDelete.isDisabled(), true);
  assert.equal([...jobs.values()].some((job) => job.projectId === pendingProject.id), false);
  mark("项目创建成功而 job 尚未返回时，仍禁止删除该上传项目");
  await page.getByRole("link", { name: "叙影成章首页", exact: true }).click();
  pendingDrafts.get("剧C")();
  pendingDrafts.delete("剧C");
  await waitFor(() => pending.has(key("剧C", 1)), "C 第三条并发上传");
  await another();
  await choose("剧D");
  await waitFor(async () => (await card("剧D").innerText()).includes("等待上传"), "D 等待上传名额");
  assert.equal(pending.size, 3);
  assert.equal(events.filter((event) => event.title === "剧D").length, 0);
  mark("3 部上传并发上限，D 等待 FIFO 名额");
  await page.getByText("查看全部项目", { exact: true }).click();
  await page.getByRole("heading", { name: "项目片单", exact: true }).waitFor({ timeout: 90000 });
  for (const title of ["剧A", "剧B", "剧C"]) {
    const project = projects.find((project) => project.name === title);
    const row = page.locator(`tbody[data-project-id='${project.id}']`);
    assert.equal(await row.getByRole("button", { name: `删除项目 ${title}`, exact: true }).isDisabled(), true);
    assert.equal(await row.getByRole("button", { name: "放弃上传", exact: true }).isDisabled(), true);
  }
  assert.equal(pending.size, 3);
  await page.screenshot({ path: join(output, "all-uploading-projects-protected.png"), fullPage: true });
  mark("路由切换保留全部上传，非当前会话 A/B/C 均禁止删除及放弃");
  await page.getByRole("link", { name: "叙影成章首页", exact: true }).click();
  await card("剧D").waitFor();
  await page.screenshot({ path: join(output, "three-uploading-one-waiting.png"), fullPage: true });
  release("剧A", { save: true, error: "模拟 A 上传确认丢失" });
  await waitFor(() => pending.has(key("剧D", 1)), "A 失败释放名额后 D 开始");
  await waitFor(async () => (await card("剧A").innerText()).includes("失败"), "A 独立错误状态");
  assert.ok(pending.has(key("剧B", 1)) && pending.has(key("剧C", 1)));
  mark("A 失败隔离，B/C 未中断，FIFO 自动开始 D");
  release("剧B");
  release("剧C");
  release("剧D");
  await waitFor(() => [...jobs.values()].filter((job) => ["剧B", "剧C", "剧D"].includes(titleFor(job)) && job.status === "queued").length === 3, "B/C/D 正常排队");
  await waitFor(async () => !(await card("剧B").innerText()).includes("上传中"), "B 界面结束上传");
  await card("剧A").click();
  await page.getByRole("alert").filter({ hasText: "模拟 A 上传确认丢失" }).waitFor();
  await page.getByRole("button", { name: "继续上传并提取", exact: true }).click();
  await waitFor(() => [...jobs.values()].every((job) => job.status === "queued"), "A 从服务端确认状态继续");
  await waitFor(async () => !(await card("剧A").innerText()).includes("上传中"), "A 界面结束上传");
  assert.equal(projects.length, 4, "retry must reuse original project");
  assert.equal(jobs.size, 4, "retry must reuse original job");
  assert.equal(events.filter((event) => event.title === "剧A" && event.episode === 1).length, 1, "lost ACK retry must skip saved episode");
  for (const title of ["剧A", "剧B", "剧C", "剧D"]) {
    const calls = events.filter((event) => event.title === title);
    assert.deepEqual(calls.map((event) => event.episode), [1, 2], `${title}: exactly one upload per episode`);
  }
  mark("确认丢失后重试先查询服务端，复用项目/任务且不重复上传已保存集");
  await page.screenshot({ path: join(output, "four-jobs-queued.png"), fullPage: true });
  for (const title of ["剧A", "剧B", "剧C", "剧D"]) {
    await waitFor(async () => !(await card(title).innerText()).includes("上传中"), `${title} 界面已提交任务`);
  }
  await page.reload();
  for (const title of ["剧A", "剧B", "剧C", "剧D"]) await card(title).waitFor({ timeout: 90000 });
  assert.equal(await page.getByRole("list", { name: "提取任务列表" }).getByRole("button").count(), 4);
  assert.equal(projects.length, 4);
  assert.equal(events.filter((event) => event.episode !== undefined).length, 8);
  mark("刷新后恢复全部 4 个独立任务，无重复项目或上传");
  await another();
  await choose("剧E");
  await waitFor(() => pending.has(key("剧E", 1)), "E 首集上传");
  release("剧E", { save: true, error: "模拟 E 草稿中断" });
  await waitFor(async () => (await card("剧E").innerText()).includes("失败"), "E 保留未完成草稿");
  await page.reload();
  await page.getByText("已保存 1 / 2 集，请重新选择原视频文件夹继续上传", { exact: true }).waitFor({ timeout: 90000 });
  assert.equal(await page.getByLabel("项目名称", { exact: true }).inputValue(), "剧E");
  await selectFolder("剧E");
  await page.getByRole("button", { name: "继续上传并提取", exact: true }).click();
  await waitFor(() => [...jobs.values()].find((job) => titleFor(job) === "剧E")?.status === "queued", "E 续传完成");
  await waitFor(async () => !(await card("剧E").innerText()).includes("上传中"), "E 界面结束上传");
  assert.equal(projects.filter((project) => project.name === "剧E").length, 1);
  assert.deepEqual(events.filter((event) => event.title === "剧E").map((event) => event.episode), [1, 2]);
  mark("未完成草稿刷新后重新选原目录，只上传剩余集并复用项目和任务");
  for (const title of ["剧F", "剧G", "剧H", "剧I"]) {
    await another();
    await choose(title);
    if (title !== "剧I") await waitFor(() => pending.has(key(title, 1)), `${title} 上传未完成`);
  }
  await waitFor(async () => (await card("剧I").innerText()).includes("等待上传"), "I 等待名额");
  const oldUploadCount = events.filter((event) => event.episode !== undefined).length;
  expireAuth = true;
  await page.getByRole("button", { name: "刷新最近项目", exact: true }).click();
  await page.getByLabel("用户名", { exact: true }).waitFor({ timeout: 90000 });
  for (const title of ["剧F", "剧G", "剧H"]) release(title);
  assert.equal(projects.some((project) => project.name === "剧I"), false);
  await page.getByLabel("用户名", { exact: true }).fill("second-test-user");
  await page.getByLabel("密码", { exact: true }).fill("test-password-only");
  await page.getByRole("button", { name: "登录", exact: true }).click();
  await page.getByRole("button", { name: "选择视频文件夹", exact: true }).waitFor({ timeout: 90000 });
  assert.equal(await page.getByLabel("项目名称", { exact: true }).count(), 0);
  assert.equal(await page.getByRole("list", { name: "提取任务列表" }).count(), 0);
  assert.equal(events.filter((event) => event.episode !== undefined).length, oldUploadCount);
  assert.equal(events.some((event) => ["剧F", "剧G", "剧H"].includes(event.title) && event.episode === 2), false);
  assert.equal(projects.some((project) => project.name === "剧I"), false);
  await page.screenshot({ path: join(output, "second-user-isolated.png"), fullPage: true });
  mark("登录过期后旧用户3个上传不再继续、1个等待不新建，第二账号不继承File或会话");
  assert.deepEqual(unexpected, []);
  assert.deepEqual(pageErrors, []);
  // Controlled HTTP failures are expected; React/provider errors always fail.
  assert.deepEqual(consoleErrors.filter((text) => !/500 \(Internal Server Error\)|401 \(Unauthorized\)/.test(text)), []);
  assert.deepEqual(blockedExternal, []);
  mark("无 pageerror、React/provider 循环、未模拟接口或外网请求");
} catch (error) {
  failure = error;
  if (page) await page.screenshot({ path: join(output, "failure.png"), fullPage: true }).catch(() => {});
} finally {
  await mkdir(output, { recursive: true });
  await writeFile(join(output, "result.json"), JSON.stringify({
    passed: !failure, checks, failure: failure ? String(failure.stack || failure) : null,
    consoleErrors, pageErrors, unexpected, blockedExternal, abortedRequests, events,
    projects: projects.map(({ id, name }) => ({ id, name })), jobs: [...jobs.values()],
  }, null, 2));
  await writeFile(join(output, "next-dev.log"), nextLog);
  if (!failure) await rm(join(output, "failure.png"), { force: true });
  await browser?.close();
  if (next && next.exitCode === null) next.kill("SIGTERM");
  api.closeAllConnections();
  await new Promise((done) => api.close(done));
  if (scratch) await rm(scratch, { recursive: true, force: true });
}
if (failure) throw failure;
console.log(JSON.stringify({ passed: true, checks: checks.map(({ name }) => name), output }, null, 2));
