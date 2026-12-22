#!/usr/bin/env node
"use strict";

const fs = require("fs");
const path = require("path");

const root = path.resolve(__dirname, "..");
function read(relative) {
  return fs.readFileSync(path.join(root, relative), "utf8");
}
function requireText(relative, snippets) {
  const source = read(relative);
  for (const snippet of snippets) {
    if (!source.includes(snippet)) {
      throw new Error(`${relative} is missing: ${snippet}`);
    }
  }
}
function forbidText(relative, snippets) {
  const source = read(relative);
  for (const snippet of snippets) {
    if (source.includes(snippet)) {
      throw new Error(`${relative} must not contain: ${snippet}`);
    }
  }
}

requireText("../.agents/skills/batch-notebook-create-room/SKILL.md", [
  "The path to the base/assignment `.ipynb` notebook.",
  "The paths to all student `.ipynb` notebooks.",
  "Which server to use:",
  "How would you like me to open the grading interface?",
  "Open and prepare everything automatically (recommended)",
  "Do not discover or guess the base/student paths",
  "Never use `--auto-confirm`",
  "Regardless of whether `task_ranges.json` was supplied by the user or generated",
  "always open the interactive review interface",
  "attachment, JSON validation, rendered HTML preview",
  "looks correct is not confirmation",
  "including the `/rooms/`",
  "never construct",
  "separate browser/web-preview action",
  "Range boundaries are inclusive",
  "exclusive boundary or put the first cell of the next task",
  "second click is inclusive, not the first cell after the range",
  "press **Confirm task ranges**",
  "navigate directly to the bare URL",
]);
requireText("docs/task-ranges-review.html", [
  'id="base-file"',
  'id="task-file"',
  'id="manual-setup"',
  "Open task ranges manually",
  'id="confirm-task-ranges"',
  "Ranges include both clicked cells",
]);
requireText("docs/task-ranges-review.js", [
  'target: "cell_range"',
  "api.replaceNotes",
  "state.draft.push",
  "Array.isArray(state.draft)",
  "not the cell after the range",
  "Choose last cell…",
  "Start cell selected:",
  "Selection restarted.",
  'header: String(task.points) + " points"',
  'comment: String(task.title) + "\\n\\nInclusive range: cells "',
]);
requireText("../.agents/skills/batch-notebook-create-room/scripts/task_ranges.py", [
  '"header": f"{task[\'points\']} points"',
  'f"{title}. "',
]);
requireText("docs/multi-notebook-grader.js", [
  "syncTaskRangePreviewNotes",
  "editTaskRangePreviewNote",
  "Choose last cell…",
  "Start cell selected:",
  'header: String(task.points) + " points"',
  'comment: String(task.title || ("Task " + (index + 1))) + "\\n\\nInclusive range: "',
  'header: String(normalized.points) + " points"',
  'download("task_ranges.confirmed.json", confirmedDefinitions)',
  "taskRangeDraftConfirmed",
  'if (fallbackToRender && !taskRangesPreviewFrame.srcdoc) renderTaskRangePreview(base)',
  "autoColorNotes: true",
  "autoColorNotes: initialHtmlExportSettings.autoColorNotes === true",
  "notebookState.replaceNotes(initialNotes)",
  'api.replaceNotes(notes, notes.map(function (note) { return note.runtime_note_id; }))',
  'aria-label',
  'target: "cell_range"',
  'state.warmGeneration',
  'var isMaximum = scoreAvailable',
  'var isPartial = scoreAvailable',
  'if (isMaximum) gradeLabel.textContent = ""',
  'notesLabel.textContent = matrixNoteCountText(noteCount)',
  'createWholeNotebookTaskMatrixCell(taskIndex, studentIndex)',
  'cell.className = "matrix-cell is-graded is-whole-notebook-task"',
  'gradeControl.className = "matrix-notebook-grade-control"',
  'noteButton.className = "matrix-whole-task-notes"',
  'showMatrixNotePreview(noteButton, state.columns[studentIndex], taskIndex)',
  'gradeMatrix.dataset.wholeGradeStructure = wholeNotebookMatrixStructure()',
  'gradeControl.textContent = "Notebook grade: " + String(notebookGrade.grade) + " / " + String(notebookGrade.maximum)',
  'gradeLabel.textContent = "Grade: " + String(grade.grade)',
  'event.code === "Space"',
  'Ctrl+Shift+Space',
]);
forbidText("docs/multi-notebook-grader.js", ["Ctrl+Shift+M", '=== "m"']);
requireText("docs/multi-notebook-grader.html", [
  'aria-keyshortcuts="Control+Shift+Space"',
  "Confirm task ranges",
  "Ranges include both clicked cells",
  "--danger-soft: #f6dddd",
  ".matrix-cell.is-graded.is-partial",
  "--matrix-score-percent",
  "multi-notebook-grader.js?v=room-grade-bootstrap-1",
  "multi-notebook-rooms.js?v=room-grade-bootstrap-1",
  "White = not graded. Green with no grade shown = maximum grade. Gray = automatic zero because no diff was detected.",
  "padding: 0.5rem 1rem 1rem;",
  ".matrix-legend { margin: 0 0 0.75rem; color: var(--muted); font-size: 0.9rem; text-align: center; }",
  ".matrix-whole-notebook-task-slot.is-horizontal:not(.is-last)",
  ".matrix-whole-notebook-task-slot.is-vertical:not(.is-last)",
  ".matrix-notebook-grade-control",
  ".matrix-whole-task-notes",
  "border-left: 4px solid var(--note-color, #ffe566)",
  "background: var(--note-color, transparent)",
  "overflow-x: hidden",
  "overflow-y: auto",
  ".matrix-cell.is-whole-notebook-task",
]);
forbidText("docs/multi-notebook-grader.html", [
  "Control+Shift+M",
  "Ctrl+Shift+M",
  ".matrix-cell.is-graded { background: var(--success-soft); box-shadow:",
  ".matrix-cell.is-automatic { background: #e9ecef; box-shadow:",
  ".matrix-cell.is-loading { background: #f4f6f8; color: var(--muted); box-shadow:",
]);
requireText("docs/notebook-viewer.js", [
  "cell-range-brace",
  "function replaceNotes(nextNotes)",
  "state.autoColorNotes = state.autoColorNotes !== false",
  "handleViewportNavigationKey",
]);
requireText("docs/viewer.html", [
  "storedSettings.autoColorNotes !== false",
  "autoColorNotes = true",
]);
requireText("private-code/multi_notebook_grader_server.py", [
  're.fullmatch(r"/api/v1/rooms/([0-9a-f-]{36})/viewpoint", path)',
  "MAX_REQUEST_BYTES = 8 * 1024 * 1024",
]);
requireText("private-code/review_task_ranges.mjs", [
  '"/usr/bin/chromedriver"',
  'using: "css selector"',
  '/element/${elementId}/value',
  'window.taskRangesReview && window.taskRangesReview.ready === true',
]);
forbidText("private-code/review_task_ranges.mjs", [
  'DOM.setFileInputFiles',
  'Runtime.evaluate',
  'readFileSync(basePath',
  'readFileSync(taskPath',
  'window.taskRangesReview.loadData(',
]);
const roomClient = read("docs/multi-notebook-rooms.js");
if (roomClient.includes("content_base64")) {
  throw new Error("docs/multi-notebook-rooms.js must not upload complete notebook files");
}
requireText("docs/multi-notebook-rooms.js", [
  "this.gradeSyncReady = false",
  "if (!this.gradeSyncReady) return;",
  "this.gradeSyncReady = true;",
  "Grader.reconcileAutomaticGrades();",
]);
requireText("docs/multi-notebook-grader.js", [
  "reconcileAutomaticGrades: function ()",
  "state.columns.forEach(ensureAutomaticGradesForColumn)",
]);

const roomStart = roomClient.indexOf("RoomAdapter.prototype.start = function");
const applyWorkspace = roomClient.indexOf("this.apply(workspace, true);", roomStart);
const enableGradeSync = roomClient.indexOf("this.gradeSyncReady = true;", roomStart);
const reconcileAutomatic = roomClient.indexOf("Grader.reconcileAutomaticGrades();", roomStart);
if (!(roomStart >= 0 && applyWorkspace > roomStart && enableGradeSync > applyWorkspace && reconcileAutomatic > enableGradeSync)) {
  throw new Error("Room grade sync must start only after the authoritative workspace is applied");
}

console.log("Batch review integration checks passed.");
