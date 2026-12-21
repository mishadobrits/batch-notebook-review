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
  'td.colSpan = Math.max(1, state.tasks.length)',
  'td.rowSpan = Math.max(1, state.tasks.length)',
  'button.className = "matrix-cell is-graded is-whole-notebook"',
  'gradeControl.className = "matrix-whole-notebook-grade-control"',
  'noteButton.className = "matrix-whole-notebook-note"',
  'showMatrixNotePreview(noteButton, state.columns[studentIndex], taskIndex)',
  'gradeMatrix.dataset.wholeGradeStructure = wholeNotebookMatrixStructure()',
  'textContent = "Grade: " + String(notebookGrade.grade) + " / " + String(notebookGrade.maximum)',
  'gradeLabel.textContent = "Grade: " + String(grade.grade)',
]);
requireText("docs/multi-notebook-grader.html", [
  'aria-keyshortcuts="Control+Shift+M"',
  "Confirm task ranges",
  "Ranges include both clicked cells",
  "--danger-soft: #f6dddd",
  ".matrix-cell.is-graded.is-partial",
  "--matrix-score-percent",
  "multi-notebook-grader.js?v=whole-notebook-task-notes-1",
  "White = not graded. Green + no grade = max grade.",
  ".matrix-whole-notebook-slot.is-horizontal .matrix-cell",
  ".matrix-whole-notebook-slot.is-vertical .matrix-whole-notebook-label",
  ".matrix-whole-notebook-notes",
  ".matrix-whole-notebook-note",
  "border-left: 4px solid var(--note-color, #ffe566)",
  "background: var(--note-color, transparent)",
  "overflow-x: hidden",
  "overflow-y: auto",
  ".matrix-whole-notebook-slot.is-vertical .matrix-cell",
  ".matrix-cell.is-whole-notebook",
]);
forbidText("docs/multi-notebook-grader.html", [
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

console.log("Batch review integration checks passed.");
