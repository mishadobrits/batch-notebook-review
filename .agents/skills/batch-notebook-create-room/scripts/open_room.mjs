#!/usr/bin/env node

import { spawn } from "node:child_process";
import { accessSync, constants, existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { delimiter, join } from "node:path";
import { fileURLToPath } from "node:url";
import process from "node:process";

class OpenRoomError extends Error {}

let activeChild = null;
let activeProfile = "";

function parseArguments(values) {
  const result = { mode: "", timeout: 120, browser: "", headless: false, closeAfterReady: false };
  for (let index = 2; index < values.length; index += 1) {
    const value = values[index];
    if (value === "--headless") result.headless = true;
    else if (value === "--close-after-ready") result.closeAfterReady = true;
    else if (["--mode", "--timeout", "--browser"].includes(value)) {
      const next = values[index + 1];
      if (!next) throw new OpenRoomError(`${value} requires a value.`);
      result[value.slice(2).replace(/-([a-z])/g, (_match, letter) => letter.toUpperCase())] = next;
      index += 1;
    } else throw new OpenRoomError(`Unknown argument: ${value}`);
  }
  result.timeout = Number(result.timeout);
  if (!["automatic", "prefilled", "instructions"].includes(result.mode)) {
    throw new OpenRoomError("--mode must be automatic, prefilled, or instructions.");
  }
  if (!Number.isFinite(result.timeout) || result.timeout <= 0) {
    throw new OpenRoomError("--timeout must be greater than zero.");
  }
  return result;
}

async function readStdin() {
  let value = "";
  for await (const chunk of process.stdin) value += chunk;
  try {
    const parsed = JSON.parse(value);
    if (!parsed || typeof parsed !== "object") throw new Error("not an object");
    return parsed;
  } catch (error) {
    throw new OpenRoomError("Expected room creation JSON on standard input.");
  }
}

function requiredText(value, label) {
  const result = String(value || "").trim();
  if (!result) throw new OpenRoomError(`${label} is required.`);
  return result;
}

function roomInput(value) {
  const roomUrl = new URL(requiredText(value.room_url, "room_url"));
  if (!["http:", "https:"].includes(roomUrl.protocol)) throw new OpenRoomError("room_url must use HTTP or HTTPS.");
  const actor = requiredText(value.actor, "actor");
  const invitation = requiredText(value.invitation, "invitation");
  const baseNotebook = requiredText(value.base_notebook, "base_notebook");
  const studentNotebooks = Array.isArray(value.student_notebooks)
    ? value.student_notebooks.map((item) => requiredText(item, "student notebook"))
    : [];
  if (!studentNotebooks.length) throw new OpenRoomError("At least one student notebook is required.");
  roomUrl.hash = new URLSearchParams({ name: actor, invitation }).toString();
  return { roomUrl: roomUrl.toString(), actor, baseNotebook, studentNotebooks };
}

function instructions(data) {
  return [
    `Select ${data.baseNotebook} as the base notebook.`,
    `Select these student notebooks: ${data.studentNotebooks.join(", ")}.`,
    "Click Verify notebooks and open room.",
  ];
}

function executable(candidate) {
  if (!candidate) return "";
  if (candidate.includes("/")) {
    try { accessSync(candidate, constants.X_OK); return candidate; } catch (_error) { return ""; }
  }
  for (const directory of String(process.env.PATH || "").split(delimiter)) {
    const path = join(directory, candidate);
    try { accessSync(path, constants.X_OK); return path; } catch (_error) { /* continue */ }
  }
  return "";
}

function browserExecutable(explicit) {
  const candidates = [
    explicit,
    process.env.CHROME_PATH,
    process.env.CHROMIUM_PATH,
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/usr/bin/google-chrome",
    "chromium",
    "chromium-browser",
    "google-chrome",
    "google-chrome-stable",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
  ];
  for (const candidate of candidates) {
    const found = executable(candidate);
    if (found) return found;
  }
  throw new OpenRoomError("No Chromium-based browser was found. Set CHROME_PATH or pass --browser.");
}

function delay(milliseconds) {
  return new Promise((resolve) => setTimeout(resolve, milliseconds));
}

async function waitForFile(path, timeoutMilliseconds) {
  const deadline = Date.now() + timeoutMilliseconds;
  while (Date.now() < deadline) {
    if (existsSync(path)) return;
    await delay(50);
  }
  throw new OpenRoomError("The browser did not expose its automation endpoint in time.");
}

async function fetchJson(url, options = {}) {
  const response = await fetch(url, options);
  if (!response.ok) throw new OpenRoomError(`Browser automation endpoint returned HTTP ${response.status}.`);
  return response.json();
}

class CdpSession {
  constructor(url) {
    this.nextId = 1;
    this.pending = new Map();
    this.socket = new WebSocket(url);
    this.ready = new Promise((resolve, reject) => {
      this.socket.addEventListener("open", resolve, { once: true });
      this.socket.addEventListener("error", () => reject(new OpenRoomError("Could not connect to browser automation.")), { once: true });
    });
    this.socket.addEventListener("message", (event) => {
      const message = JSON.parse(String(event.data));
      if (!message.id || !this.pending.has(message.id)) return;
      const { resolve, reject } = this.pending.get(message.id);
      this.pending.delete(message.id);
      if (message.error) reject(new OpenRoomError(message.error.message || "Browser automation command failed."));
      else resolve(message.result || {});
    });
  }

  async send(method, params = {}) {
    await Promise.race([
      this.ready,
      delay(10000).then(() => { throw new OpenRoomError("Timed out while connecting to browser automation."); }),
    ]);
    const id = this.nextId;
    this.nextId += 1;
    const result = new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new OpenRoomError(`Browser command timed out: ${method}.`));
      }, 10000);
      this.pending.set(id, {
        resolve: (value) => { clearTimeout(timer); resolve(value); },
        reject: (error) => { clearTimeout(timer); reject(error); },
      });
    });
    this.socket.send(JSON.stringify({ id, method, params }));
    return result;
  }

  close() {
    this.socket.close();
  }
}

async function waitFor(session, expression, timeoutMilliseconds, label) {
  const deadline = Date.now() + timeoutMilliseconds;
  while (Date.now() < deadline) {
    const evaluated = await session.send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
    if (evaluated.exceptionDetails) throw new OpenRoomError(`Browser evaluation failed while waiting for ${label}.`);
    if (evaluated.result && evaluated.result.value) return evaluated.result.value;
    await delay(100);
  }
  throw new OpenRoomError(`Timed out while waiting for ${label}.`);
}

async function selectFiles(session, selector, files) {
  const document = await session.send("DOM.getDocument", { depth: -1, pierce: true });
  const selected = await session.send("DOM.querySelector", { nodeId: document.root.nodeId, selector });
  if (!selected.nodeId) throw new OpenRoomError(`Could not find ${selector}.`);
  await session.send("DOM.setFileInputFiles", { nodeId: selected.nodeId, files });
}

async function launchAndOpen(data, argumentsValue) {
  const browser = browserExecutable(argumentsValue.browser);
  const profile = mkdtempSync(join(tmpdir(), "batch-notebook-review-browser-"));
  activeProfile = profile;
  const browserArguments = [
    `--user-data-dir=${profile}`,
    "--remote-debugging-port=0",
    "--remote-allow-origins=*",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-dev-shm-usage",
    // Keep visible automation stable while several notebook columns are open
    // and neighboring columns are being warmed in the background.
    "--disable-gpu",
    "--disable-gpu-compositing",
    "--start-maximized",
    "--window-size=1600,1000",
  ];
  if (argumentsValue.headless) browserArguments.push("--headless=new");
  if (typeof process.getuid === "function" && process.getuid() === 0) browserArguments.push("--no-sandbox");
  browserArguments.push("about:blank");
  const child = spawn(browser, browserArguments, {
    detached: !argumentsValue.closeAfterReady,
    stdio: "ignore",
  });
  activeChild = child;
  child.on("error", () => {});
  if (!argumentsValue.closeAfterReady) child.unref();

  const timeoutMilliseconds = argumentsValue.timeout * 1000;
  const portFile = join(profile, "DevToolsActivePort");
  await waitForFile(portFile, Math.min(timeoutMilliseconds, 20000));
  const [port] = readFileSync(portFile, "utf8").trim().split(/\r?\n/);
  const page = await fetchJson(
    `http://127.0.0.1:${port}/json/new?${encodeURIComponent(data.roomUrl)}`,
    { method: "PUT" }
  );
  if (!page || !page.webSocketDebuggerUrl) throw new OpenRoomError("The browser did not create an automatable page.");
  const session = new CdpSession(page.webSocketDebuggerUrl);
  await session.send("Page.enable");
  await session.send("Runtime.enable");
  await session.send("DOM.enable");
  await waitFor(
    session,
    "document.readyState === 'complete' && document.getElementById('room-actor') && document.getElementById('base-file')",
    timeoutMilliseconds,
    "the room form"
  );
  await waitFor(
    session,
    `document.getElementById('room-actor').value === ${JSON.stringify(data.actor)} && document.getElementById('room-invitation').value.length > 0 && !window.location.href.includes('invitation=')`,
    timeoutMilliseconds,
    "the prefilled name and invitation"
  );

  if (argumentsValue.mode === "automatic") {
    await selectFiles(session, "#base-file", [data.baseNotebook]);
    await selectFiles(session, "#student-files", data.studentNotebooks);
    await waitFor(
      session,
      `document.getElementById('base-file').files.length === 1 && document.querySelectorAll('#student-file-list .file-list-row').length === ${data.studentNotebooks.length}`,
      timeoutMilliseconds,
      "the selected notebook files"
    );
    await session.send("Runtime.evaluate", { expression: "document.getElementById('open-selected').click()" });
    const stateExpression = `(() => {
      const app = document.getElementById('app');
      const status = document.getElementById('load-status');
      if (status && status.classList.contains('error')) throw new Error(status.textContent || 'The room rejected the notebooks.');
      return !!(app && !app.hidden);
    })()`;
    await waitFor(session, stateExpression, timeoutMilliseconds, "the grading workspace");
  }

  if (argumentsValue.closeAfterReady) {
    await session.send("Browser.close");
    if (child.exitCode === null) {
      await Promise.race([
        new Promise((resolve) => child.once("exit", resolve)),
        delay(10000).then(() => { if (child.exitCode === null) child.kill("SIGTERM"); }),
      ]);
    }
    rmSync(profile, { recursive: true, force: true });
  } else {
    session.close();
    const cleanup = spawn(
      process.execPath,
      [fileURLToPath(import.meta.url), "--cleanup-profile", profile, String(child.pid)],
      { detached: true, stdio: "ignore" }
    );
    cleanup.unref();
  }
  activeChild = null;
  activeProfile = "";
  return browser;
}

async function cleanupProfile(path, pidValue) {
  const expectedPrefix = join(tmpdir(), "batch-notebook-review-browser-");
  if (!path.startsWith(expectedPrefix)) return;
  const pid = Number(pidValue);
  if (!Number.isInteger(pid) || pid <= 0) return;
  while (true) {
    try { process.kill(pid, 0); }
    catch (_error) { break; }
    await delay(1000);
  }
  rmSync(path, { recursive: true, force: true });
}

async function main() {
  const argumentsValue = parseArguments(process.argv);
  const data = roomInput(await readStdin());
  const manualInstructions = instructions(data);
  if (argumentsValue.mode === "instructions") {
    return {
      status: "link_ready",
      opened: false,
      fully_opened: false,
      prefilled_room_url: data.roomUrl,
      instructions: manualInstructions,
    };
  }
  const browser = await launchAndOpen(data, argumentsValue);
  if (argumentsValue.mode === "prefilled") {
    return {
      status: "prefilled_room_opened",
      opened: true,
      fully_opened: false,
      browser,
      prefilled_room_url: data.roomUrl,
      instructions: manualInstructions,
    };
  }
  return {
    status: "room_opened",
    opened: true,
    fully_opened: true,
    browser,
    selected_base_notebook: data.baseNotebook,
    selected_student_notebooks: data.studentNotebooks,
  };
}

if (process.argv[2] === "--cleanup-profile") {
  await cleanupProfile(process.argv[3] || "", process.argv[4] || "");
} else {
  try {
    const result = await main();
    process.stdout.write(`${JSON.stringify(result)}\n`);
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    if (activeChild && activeChild.exitCode === null) activeChild.kill("SIGTERM");
    if (activeProfile) rmSync(activeProfile, { recursive: true, force: true });
    process.stderr.write(`error: ${message}\n`);
    process.exit(2);
  }
}
