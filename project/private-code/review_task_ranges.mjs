#!/usr/bin/env node

import { accessSync, constants, existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { basename, delimiter, join } from "node:path";
import { spawn } from "node:child_process";

// Rendering a full notebook with the shared Markdown/KaTeX viewer can take
// longer than a small smoke-test page, especially on the first load.
const CDP_TIMEOUT = 180000;
let child = null;
let profile = "";
function debug(message) { if (process.env.REVIEW_DEBUG) process.stderr.write(`[review-task-ranges] ${message}\n`); }

class ReviewError extends Error {}

function parseArgs(argv) {
  const result = { url: "", base: "", tasks: "", output: "", timeout: 3600, browser: "", headless: false, autoConfirm: false };
  for (let i = 2; i < argv.length; i += 1) {
    const value = argv[i];
    if (value === "--headless") result.headless = true;
    else if (value === "--auto-confirm") result.autoConfirm = true;
    else if (["--url", "--base", "--tasks", "--output", "--timeout", "--browser"].includes(value)) {
      const next = argv[++i];
      if (!next) throw new ReviewError(`${value} requires a value.`);
      result[value.slice(2).replace(/-([a-z])/g, (_m, c) => c.toUpperCase())] = next;
    } else throw new ReviewError(`Unknown argument: ${value}`);
  }
  if (!result.url || !result.base || !result.tasks) throw new ReviewError("--url, --base, and --tasks are required.");
  result.timeout = Number(result.timeout);
  if (!Number.isFinite(result.timeout) || result.timeout <= 0) throw new ReviewError("--timeout must be greater than zero.");
  return result;
}

function executable(candidate) {
  if (!candidate) return "";
  if (candidate.includes("/")) { try { accessSync(candidate, constants.X_OK); return candidate; } catch (_error) { return ""; } }
  for (const directory of String(process.env.PATH || "").split(delimiter)) { const path = join(directory, candidate); try { accessSync(path, constants.X_OK); return path; } catch (_error) {} }
  return "";
}

function browserExecutable(explicit) {
  for (const candidate of [explicit, process.env.CHROME_PATH, process.env.CHROMIUM_PATH, "/usr/bin/chromium", "/usr/bin/chromium-browser", "chromium", "google-chrome"]) {
    const found = executable(candidate); if (found) return found;
  }
  throw new ReviewError("No Chromium-based browser was found.");
}

function delay(ms) { return new Promise((resolve) => setTimeout(resolve, ms)); }
async function waitForFile(path, timeout) { const end = Date.now() + timeout; while (Date.now() < end) { if (existsSync(path)) return; await delay(50); } throw new ReviewError("The browser did not expose its automation endpoint in time."); }
async function fetchJson(url, options) { const response = await fetch(url, options); if (!response.ok) throw new ReviewError(`Browser endpoint returned HTTP ${response.status}.`); return response.json(); }

class CdpSession {
  constructor(url) {
    this.nextId = 1; this.pending = new Map(); this.socket = new WebSocket(url);
    this.ready = new Promise((resolve, reject) => { this.socket.addEventListener("open", resolve, { once: true }); this.socket.addEventListener("error", () => reject(new ReviewError("Could not connect to browser automation.")), { once: true }); });
    this.socket.addEventListener("message", (event) => { const message = JSON.parse(String(event.data)); const pending = this.pending.get(message.id); if (!pending) return; this.pending.delete(message.id); if (message.error) pending.reject(new ReviewError(message.error.message || "Browser command failed.")); else pending.resolve(message.result || {}); });
  }
  async send(method, params = {}) {
    await Promise.race([this.ready, delay(10000).then(() => { throw new ReviewError("Timed out while connecting to browser automation."); })]);
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => { this.pending.delete(id); reject(new ReviewError(`Browser command timed out: ${method}.`)); }, CDP_TIMEOUT);
      this.pending.set(id, { resolve: (value) => { clearTimeout(timer); resolve(value); }, reject: (error) => { clearTimeout(timer); reject(error); } });
      this.socket.send(JSON.stringify({ id, method, params }));
    });
  }
  close() { this.socket.close(); }
}

async function waitFor(session, expression, timeout, label) {
  const end = Date.now() + timeout;
  while (Date.now() < end) {
    const evaluated = await session.send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
    if (evaluated.exceptionDetails) throw new ReviewError(`Browser evaluation failed while waiting for ${label}.`);
    if (evaluated.result && evaluated.result.value) return evaluated.result.value;
    await delay(150);
  }
  throw new ReviewError(`Timed out while waiting for ${label}.`);
}

async function setFile(session, selector, path) {
  const document = await session.send("DOM.getDocument", { depth: -1, pierce: true });
  const selected = await session.send("DOM.querySelector", { nodeId: document.root.nodeId, selector });
  if (!selected.nodeId) throw new ReviewError(`Could not find ${selector}.`);
  await session.send("DOM.setFileInputFiles", { nodeId: selected.nodeId, files: [path] });
}

function reviewUrlCandidates(value) {
  const url = new URL(String(value).trim());
  if (!["http:", "https:"].includes(url.protocol)) throw new ReviewError("--url must use HTTP or HTTPS.");
  const cacheBust = (candidate) => {
    candidate.searchParams.set("v", "task-ranges-review-12");
    return candidate;
  };
  const basePath = url.pathname.replace(/\/+$/, "");
  // criteria_workspace_server.py serves the review page directly from its
  // docs root. The multi-notebook room server keeps its assets below /rooms.
  // Accept both server URL shapes because agents may be given either one.
  if (basePath === "/rooms" || basePath.startsWith("/rooms/")) {
    url.pathname = "/rooms/task-ranges-review.html";
    return [cacheBust(url).toString()];
  }
  const criteriaUrl = new URL(url.toString());
  criteriaUrl.pathname = (basePath ? basePath : "") + "/task-ranges-review.html";
  const roomUrl = new URL(url.toString());
  roomUrl.pathname = "/rooms/task-ranges-review.html";
  return [cacheBust(criteriaUrl).toString(), cacheBust(roomUrl).toString()];
}

async function reviewUrl(value) {
  const candidates = reviewUrlCandidates(value);
  for (const candidate of candidates) {
    try {
      const response = await fetch(candidate, { method: "GET", redirect: "manual" });
      if (response.ok) { debug(`review page selected: ${candidate}`); return candidate; }
    } catch (_error) {}
  }
  throw new ReviewError(`Could not find task-range review interface. Tried: ${candidates.join(", ")}`);
}

async function run(args) {
  // Validate all inputs before launching Chromium.  The review page starts in
  // a waiting state, which is only useful while the agent is transferring
  // already prepared files.  Never show that page while task_ranges.json is
  // still missing, malformed, or empty.
  const basePath = args.base;
  const taskPath = args.tasks;
  accessSync(basePath, constants.R_OK);
  accessSync(taskPath, constants.R_OK);
  const baseData = JSON.parse(readFileSync(basePath, "utf8").replace(/^\uFEFF/, ""));
  const taskData = JSON.parse(readFileSync(taskPath, "utf8").replace(/^\uFEFF/, ""));
  if (!baseData || typeof baseData !== "object" || !Array.isArray(baseData.cells)) {
    throw new ReviewError("The base file is not a Jupyter notebook.");
  }
  if (!Array.isArray(taskData) || taskData.length === 0) {
    throw new ReviewError("task_ranges.json must be a non-empty array. Generate it before opening the review interface.");
  }
  const browser = browserExecutable(args.browser);
  profile = mkdtempSync(join(tmpdir(), "matrix-grader-review-browser-"));
  const browserArgs = [
    `--user-data-dir=${profile}`, "--remote-debugging-port=0", "--remote-allow-origins=*",
    "--no-first-run", "--no-default-browser-check", "--disable-dev-shm-usage",
    "--disable-gpu", "--disable-gpu-compositing", "--window-size=1600,1000",
  ];
  if (args.headless) browserArgs.push("--headless=new", "--disable-gpu");
  if (typeof process.getuid === "function" && process.getuid() === 0) browserArgs.push("--no-sandbox");
  browserArgs.push("about:blank");
  child = spawn(browser, browserArgs, { detached: true, stdio: "ignore" }); child.unref();
  const timeout = args.timeout * 1000;
  const portFile = join(profile, "DevToolsActivePort"); await waitForFile(portFile, Math.min(timeout, 20000));
  const [port] = readFileSync(portFile, "utf8").trim().split(/\r?\n/);
  const page = await fetchJson(`http://127.0.0.1:${port}/json/new?${encodeURIComponent(await reviewUrl(args.url))}`, { method: "PUT" });
  const session = new CdpSession(page.webSocketDebuggerUrl);
  debug("connected");
  try {
    await session.send("Page.enable"); await session.send("Runtime.enable"); await session.send("DOM.enable");
    debug("domains enabled");
    await waitFor(session, "document.readyState === 'complete' && document.getElementById('base-file') && document.getElementById('task-file')", timeout, "the review page");
    debug("page ready");
    await setFile(session, "#base-file", basePath); debug("base selected"); await setFile(session, "#task-file", taskPath); debug("tasks selected");
    const loaded = await session.send("Runtime.evaluate", {
      expression: `window.taskRangesReview.loadData(${JSON.stringify(baseData)}, ${JSON.stringify(taskData)}, ${JSON.stringify(basename(basePath))})`,
      returnByValue: true,
    });
    if (loaded.exceptionDetails) throw new ReviewError("The review page could not receive the base notebook and task ranges.");
    debug("load requested");
    await waitFor(session, "window.taskRangesReview && window.taskRangesReview.ready === true", timeout, "loaded task ranges");
    debug("ranges loaded");
    if (args.autoConfirm) await session.send("Runtime.evaluate", { expression: "document.getElementById('confirm-task-ranges').click()" });
    debug("confirm requested");
    const result = await waitFor(session, "window.taskRangesReview.confirmed === true && window.taskRangesReview.result", timeout, "user confirmation");
    debug("confirmed");
    if (args.output) writeFileSync(args.output, `${JSON.stringify(result, null, 2)}\n`, "utf8");
    await session.send("Browser.close").catch(() => {});
    return { status: "confirmed", output: args.output || null, task_ranges: result };
  } finally { session.close(); }
}

try { process.stdout.write(`${JSON.stringify(await run(parseArgs(process.argv)))}\n`); }
catch (error) { if (child && child.exitCode === null) child.kill("SIGTERM"); process.stderr.write(`error: ${error instanceof Error ? error.message : String(error)}\n`); process.exitCode = 2; }
finally { if (profile) rmSync(profile, { recursive: true, force: true }); }
