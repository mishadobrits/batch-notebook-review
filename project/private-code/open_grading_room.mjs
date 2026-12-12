#!/usr/bin/env node

import { accessSync, constants, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { spawn } from "node:child_process";

function parseArgs(argv) {
  const result = { url: "", actor: "", invitation: "", base: "", students: [], taskRanges: "", browser: "", timeout: 180000 };
  for (let index = 2; index < argv.length; index += 1) {
    const key = argv[index];
    if (key === "--student") result.students.push(argv[++index]);
    else if (["--url", "--actor", "--invitation", "--base", "--task-ranges", "--browser", "--timeout"].includes(key)) result[key.slice(2).replace(/-([a-z])/g, (_m, c) => c.toUpperCase())] = argv[++index];
    else throw new Error(`Unknown argument: ${key}`);
  }
  if (!result.url || !result.actor || !result.invitation || !result.base || !result.students.length) throw new Error("--url, --actor, --invitation, --base, and at least one --student are required.");
  result.timeout = Number(result.timeout);
  return result;
}

function executable(explicit) {
  const candidates = [explicit, process.env.CHROME_PATH, process.env.CHROMIUM_PATH, "/usr/bin/chromium", "/usr/bin/chromium-browser", "chromium", "google-chrome"].filter(Boolean);
  for (const candidate of candidates) {
    if (candidate.includes("/")) { try { accessSync(candidate, constants.X_OK); return candidate; } catch {} }
    else for (const directory of String(process.env.PATH || "").split(":")) { const path = join(directory, candidate); try { accessSync(path, constants.X_OK); return path; } catch {} }
  }
  throw new Error("No Chromium-based browser was found.");
}

const delay = (milliseconds) => new Promise((resolve) => setTimeout(resolve, milliseconds));
async function fetchJson(url, options) { const response = await fetch(url, options); if (!response.ok) throw new Error(`Browser endpoint returned HTTP ${response.status}.`); return response.json(); }
async function waitFor(check, label, timeout) { const end = Date.now() + timeout; while (Date.now() < end) { if (await check()) return; await delay(100); } throw new Error(`Timed out waiting for ${label}.`); }

class Cdp {
  constructor(url) {
    this.nextId = 1; this.pending = new Map(); this.socket = new WebSocket(url);
    this.ready = new Promise((resolve, reject) => { this.socket.addEventListener("open", resolve, { once: true }); this.socket.addEventListener("error", reject, { once: true }); });
    this.socket.addEventListener("message", (event) => { const message = JSON.parse(event.data); const pending = this.pending.get(message.id); if (!pending) return; this.pending.delete(message.id); if (message.error) pending.reject(new Error(message.error.message)); else pending.resolve(message.result || {}); });
    this.socket.addEventListener("close", () => {
      for (const pending of this.pending.values()) pending.reject(new Error("The browser page closed the DevTools connection."));
      this.pending.clear();
    });
  }
  async send(method, params = {}) {
    await this.ready;
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`Browser command timed out: ${method}.`));
      }, 30000);
      this.pending.set(id, {
        resolve: (value) => { clearTimeout(timer); resolve(value); },
        reject: (error) => { clearTimeout(timer); reject(error); },
      });
      this.socket.send(JSON.stringify({ id, method, params }));
    });
  }
  async evaluate(expression) { const result = await this.send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true }); if (result.exceptionDetails) throw new Error(result.exceptionDetails.text || "Browser evaluation failed"); return result.result && result.result.value; }
  async setFiles(selector, files) { const document = await this.send("DOM.getDocument", { depth: -1 }); const node = await this.send("DOM.querySelector", { nodeId: document.root.nodeId, selector }); if (!node.nodeId) throw new Error(`Could not find ${selector}.`); await this.send("DOM.setFileInputFiles", { nodeId: node.nodeId, files }); }
  close() { this.socket.close(); }
}

async function main() {
  const args = parseArgs(process.argv);
  const browser = executable(args.browser);
  const profile = mkdtempSync(join(tmpdir(), "matrix-grader-room-browser-"));
  const child = spawn(browser, [
    `--user-data-dir=${profile}`, "--remote-debugging-port=0", "--remote-allow-origins=*",
    "--no-first-run", "--no-default-browser-check", "--disable-dev-shm-usage",
    "--disable-gpu", "--disable-gpu-compositing", "--window-size=1600,1000", "about:blank",
  ], { detached: true, stdio: "ignore" });
  child.unref();
  try {
    const portFile = join(profile, "DevToolsActivePort");
    await waitFor(() => { try { return Boolean(readFileSync(portFile, "utf8")); } catch { return false; } }, "browser automation endpoint", Math.min(args.timeout, 20000));
    const port = readFileSync(portFile, "utf8").trim().split(/\r?\n/)[0];
    const page = await fetchJson(`http://127.0.0.1:${port}/json/new?${encodeURIComponent(args.url)}`, { method: "PUT" });
    const session = new Cdp(page.webSocketDebuggerUrl);
    await session.send("Page.enable"); await session.send("Runtime.enable"); await session.send("DOM.enable");
    await waitFor(() => session.evaluate("document.readyState === 'complete' && document.getElementById('base-file') && document.getElementById('student-files') && document.getElementById('open-selected') && document.getElementById('room-actor') && document.getElementById('room-invitation')"), "room setup page", args.timeout);
    await session.evaluate(`document.getElementById('room-actor').value=${JSON.stringify(args.actor)};document.getElementById('room-invitation').value=${JSON.stringify(args.invitation)}`);
    await session.setFiles("#base-file", [args.base]);
    await session.setFiles("#student-files", args.students);
    await session.evaluate("['#base-file','#student-files'].forEach(function(selector){var input=document.querySelector(selector);input.dispatchEvent(new Event('input',{bubbles:true}));input.dispatchEvent(new Event('change',{bubbles:true}));})");
    await waitFor(() => session.evaluate(`Boolean(window.MultiNotebookGrader && window.MultiNotebookGrader.selectedFiles().base && window.MultiNotebookGrader.selectedFiles().students.length === ${args.students.length})`), "all selected notebooks", args.timeout);
    if (args.taskRanges && await session.evaluate("Boolean(document.getElementById('task-file') && !document.getElementById('task-file').hidden)")) await session.setFiles("#task-file", [args.taskRanges]);
    await session.evaluate("document.getElementById('open-selected').click()");
    await waitFor(() => session.evaluate("document.getElementById('app') && document.getElementById('app').hidden === false"), "grader workspace", args.timeout);
    const studentCount = await session.evaluate("document.querySelectorAll('.submission-column').length");
    if (Number(studentCount) !== args.students.length) throw new Error(`The grader opened ${studentCount} student columns, expected ${args.students.length}.`);
    console.log(JSON.stringify({ status: "opened", url: args.url, students: studentCount }));
    session.close();
  } finally {
    rmSync(profile, { recursive: true, force: true });
  }
}

main().catch((error) => { process.stderr.write(`error: ${error.message}\n`); process.exitCode = 2; });
