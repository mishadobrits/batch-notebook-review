# Restricted room control

The control script proves possession of the complete notebook set, receives an opaque handle for each student file, and obtains a short-lived restricted agent session. It cannot read server-side student names or notebook source.

Pass the room URL, invitation, actor, base notebook, and every student notebook before the operation name:

```text
python3 scripts/room_control.py \
  --room-url ROOM_URL \
  --invitation INVITATION \
  --actor ACTOR \
  --base BASE.ipynb \
  --student-file ONE.ipynb \
  --student-file TWO.ipynb \
  workspace
```

Available operations are:

- `workspace` — read tasks, submissions, notes, grades, versions, and the current change sequence;
- `changes --after SEQUENCE` — read note and grade changes after a known sequence;
- `viewpoint --student STUDENT.ipynb --position JSON` — move the shared grader view to the selected notebook. `JSON` accepts zero-based `logicalIndex` and/or a `progress` value from 0 to 1;
- `note-create`, `note-update`, and `note-delete`;
- `task-grade-set` and `task-grade-delete`;
- `notebook-grade-set` and `notebook-grade-delete`.

Every mutation operation takes `--student STUDENT.ipynb`. Note updates and deletions also take `--note-id`; task-grade operations take `--task-id`. Set and note-create/update operations take `--payload`.

## Note payload

Pass a JSON object with a non-empty `anchors` array. `runtime_note_id` is optional for creation because the script generates it.

```json
{
  "header": "Optional heading",
  "comment": "- Explain the issue\n- Refer to `variable_name` precisely",
  "anchors": [
    {"target": "cell", "cell_id": "cell-id", "substring": "exact source text", "occurrence": 0}
  ]
}
```

Use an exact half-open character `range`, a `cell_range`, or a note-to-note anchor when substring anchoring is not appropriate. Resolve cell IDs and source text from the local notebook.

For a whole-cell or contiguous-cell anchor, use:

```json
{"target": "cell_range", "start_cell_id": "first-id", "end_cell_id": "last-id"}
```

For a child note anchored to an existing note, use:

```json
{"target": "note", "parent_runtime_note_id": "PARENT_NOTE_UUID", "substring": "exact note text", "occurrence": 0}
```

## Grade payloads

Task grade:

```json
{"grade": 3, "comment": "Optional explanation"}
```

Whole-notebook grade:

```json
{"grade": 8, "maximum": 10, "comment": "Optional explanation"}
```

Task grades and a whole-notebook grade are alternative manual grading modes. Pass `"replace_notebook_grade": true` or `"replace_task_grades": true` only when the user explicitly asks to switch modes.

## Concurrent edits

The script reads current state immediately before a mutation and sends the current resource version with `If-Match`. Creation uses `If-None-Match: *`. A `stale_write` response means another grader changed the resource after it was read. Treat the response's `current` value as authoritative and ask before reconciling a meaningful conflict.

Stop mutations on `room_inactive`. On `session_required`, the script reacquires access once from the invitation and exact notebook set held in memory.

Do not automatically add `replace_notebook_grade` or `replace_task_grades` after a `grade_mode_conflict`. Confirm the intended grading-mode change with the user. If the exact notebook set fails verification, ask for the original unchanged files rather than attempting to identify a matching subset.
