#!/usr/bin/env node

import { accessSync, constants, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { delimiter, join } from "node:path";
import { spawn } from "node:child_process";
import { createServer } from "node:net";

let child = null;
let profile = "";
function debug(message) { if (process.env.REVIEW_DEBUG) process.stderr.write(`[review-task-ranges] ${message}\n`); }

class ReviewError extends Error {}

function parseArgs(argv) {
  const result = { url: "", base: "", tasks: "", output: "", timeout: 3600, browser: "", driver: "", headless: false, autoConfirm: false };
  for (let i = 2; i < argv.length; i += 1) {
    const value = argv[i];
    if (value === "--headless") result.headless = true;
    else if (value === "--auto-confirm") result.autoConfirm = true;
    else if (["--url", "--base", "--tasks", "--output", "--timeout", "--browser", "--driver"].includes(value)) {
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

function driverExecutable(explicit) {
  for (const candidate of [explicit, process.env.CHROMEDRIVER_PATH, "/usr/bin/chromedriver", "chromedriver"]) {
    const found = executable(candidate); if (found) return found;
  }
  throw new ReviewError("No ChromeDriver executable was found. Install the driver matching Chromium or pass --driver.");
}

function delay(ms) { return new Promise((resolve) => setTimeout(resolve, ms)); }
async function freePort() {
  return new Promise((resolve, reject) => {
    const server = createServer();
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      const port = address && typeof address === "object" ? address.port : 0;
      server.close((error) => error ? reject(error) : resolve(port));
    });
  });
}

async function webdriverRequest(driverUrl, path, method = "GET", payload = null) {
  const response = await fetch(driverUrl + path, {
    method,
    headers: payload === null ? undefined : { "Content-Type": "application/json" },
    body: payload === null ? undefined : JSON.stringify(payload),
  });
  const data = await response.json().catch(() => ({}));
  const error = data && data.value && data.value.error;
  if (!response.ok || error) {
    const message = data && data.value && data.value.message;
    throw new ReviewError(message || `WebDriver returned HTTP ${response.status}.`);
  }
  return data.value;
}

async function waitForDriver(driverUrl, timeout) {
  const end = Date.now() + timeout;
  while (Date.now() < end) {
    try { const status = await webdriverRequest(driverUrl, "/status"); if (status && status.ready) return; }
    catch (_error) {}
    await delay(50);
  }
  throw new ReviewError("ChromeDriver did not become ready in time.");
}

async function execute(driverUrl, sessionId, script) {
  return webdriverRequest(driverUrl, `/session/${sessionId}/execute/sync`, "POST", { script: `return (${script});`, args: [] });
}

async function waitFor(driverUrl, sessionId, expression, timeout, label) {
  const end = Date.now() + timeout;
  while (Date.now() < end) {
    const value = await execute(driverUrl, sessionId, expression);
    if (value) return value;
    await delay(150);
  }
  throw new ReviewError(`Timed out while waiting for ${label}.`);
}

const ELEMENT_KEY = "element-6066-11e4-a52e-4f735466cecf";
async function findElement(driverUrl, sessionId, selector) {
  const found = await webdriverRequest(driverUrl, `/session/${sessionId}/element`, "POST", { using: "css selector", value: selector });
  const elementId = found && found[ELEMENT_KEY];
  if (!elementId) throw new ReviewError(`Could not find ${selector}.`);
  return elementId;
}

async function setFile(driverUrl, sessionId, selector, path) {
  const elementId = await findElement(driverUrl, sessionId, selector);
  await webdriverRequest(driverUrl, `/session/${sessionId}/element/${elementId}/value`, "POST", { text: path, value: Array.from(path) });
}

async function click(driverUrl, sessionId, selector) {
  const elementId = await findElement(driverUrl, sessionId, selector);
  await webdriverRequest(driverUrl, `/session/${sessionId}/element/${elementId}/click`, "POST", {});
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
  // Check that both inputs exist before launching Chromium, but leave their
  // contents to the browser. WebDriver sends only the paths to the file-input
  // elements, matching a real Selenium upload instead of using raw CDP.
  const basePath = args.base;
  const taskPath = args.tasks;
  accessSync(basePath, constants.R_OK);
  accessSync(taskPath, constants.R_OK);
  const browser = browserExecutable(args.browser);
  const driver = driverExecutable(args.driver);
  profile = mkdtempSync(join(tmpdir(), "matrix-grader-review-browser-"));
  const browserArgs = [
    `--user-data-dir=${profile}`,
    "--no-first-run", "--no-default-browser-check", "--disable-dev-shm-usage",
    "--disable-gpu", "--disable-gpu-compositing", "--window-size=1600,1000",
  ];
  if (args.headless) browserArgs.push("--headless=new", "--disable-gpu");
  if (typeof process.getuid === "function" && process.getuid() === 0) browserArgs.push("--no-sandbox");
  const timeout = args.timeout * 1000;
  const driverPort = await freePort();
  const driverUrl = `http://127.0.0.1:${driverPort}`;
  child = spawn(driver, [`--port=${driverPort}`], { detached: true, stdio: "ignore" }); child.unref();
  await waitForDriver(driverUrl, Math.min(timeout, 20000));
  const session = await webdriverRequest(driverUrl, "/session", "POST", {
    capabilities: { alwaysMatch: { browserName: "chrome", "goog:chromeOptions": { binary: browser, args: browserArgs } } },
  });
  const sessionId = session && session.sessionId;
  if (!sessionId) throw new ReviewError("ChromeDriver did not create a browser session.");
  debug("WebDriver session created");
  try {
    await webdriverRequest(driverUrl, `/session/${sessionId}/url`, "POST", { url: await reviewUrl(args.url) });
    await waitFor(driverUrl, sessionId, "document.readyState === 'complete' && document.getElementById('base-file') && document.getElementById('task-file')", timeout, "the review page");
    debug("page ready");
    await setFile(driverUrl, sessionId, "#base-file", basePath); debug("base selected"); await setFile(driverUrl, sessionId, "#task-file", taskPath); debug("tasks selected");
    debug("files selected; waiting for browser-side loading");
    await waitFor(driverUrl, sessionId, "window.taskRangesReview && window.taskRangesReview.ready === true", timeout, "loaded task ranges");
    debug("ranges loaded");
    if (args.autoConfirm) { await click(driverUrl, sessionId, "#confirm-task-ranges"); debug("confirm requested"); }
    else debug("waiting for user confirmation");
    const result = await waitFor(driverUrl, sessionId, "window.taskRangesReview.confirmed === true && window.taskRangesReview.result", timeout, "user confirmation");
    debug("confirmed");
    if (args.output) writeFileSync(args.output, `${JSON.stringify(result, null, 2)}\n`, "utf8");
    return { status: "confirmed", output: args.output || null, task_ranges: result };
  } finally {
    await webdriverRequest(driverUrl, `/session/${sessionId}`, "DELETE").catch(() => {});
    if (child && child.exitCode === null) child.kill("SIGTERM");
    child = null;
  }
}

try { process.stdout.write(`${JSON.stringify(await run(parseArgs(process.argv)))}\n`); }
catch (error) { if (child && child.exitCode === null) child.kill("SIGTERM"); process.stderr.write(`error: ${error instanceof Error ? error.message : String(error)}\n`); process.exitCode = 2; }
finally { if (profile) rmSync(profile, { recursive: true, force: true }); }
