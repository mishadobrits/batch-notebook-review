---
name: batch-notebook-control-room
description: Read and change notes, grades, or the grader viewpoint in an existing Batch Notebook Review room through its restricted agent API. Use when the user asks an agent to inspect grading state, navigate to a notebook position, or create, edit, or delete notebook notes, task grades, or whole-notebook grades.
---

# Control a grading room

1. Obtain the room URL, invitation, actor name, exact base notebook, every exact student notebook, and the requested change. Ask only for missing inputs.
2. Read [references/room-control.md](references/room-control.md) before mutating notes or grades.
3. Run `scripts/room_control.py` with the common access arguments and one operation. Use `--student` with the local student notebook path; the script resolves the opaque server handle.
4. For note or grade bodies, write JSON to a temporary payload file and pass `--payload`. Prefer Markdown bullets and backticks in note comments. Use LaTeX only when mathematical notation is necessary.
5. If the server reports a concurrent edit, show the authoritative current resource and ask the user how to reconcile it. Do not retry an overwrite automatically.
6. Report the affected notebook, task or note, and the resulting change in plain language.

To move the visible grader to a student's notebook and position, run `viewpoint` with the local student path and a JSON position. The position may contain `logicalIndex` (zero-based logical cell index), `progress` (0–1 within the notebook), or both. The open room follows this shared viewpoint automatically.

Examples:

```text
python3 scripts/room_control.py COMMON_ARGS workspace
python3 scripts/room_control.py COMMON_ARGS note-create --student student.ipynb --payload note.json
python3 scripts/room_control.py COMMON_ARGS task-grade-set --student student.ipynb --task-id TASK_ID --payload grade.json
python3 scripts/room_control.py COMMON_ARGS viewpoint --student student.ipynb --position '{"logicalIndex": 12, "progress": 0}'
```

`COMMON_ARGS` means `--room-url`, `--invitation`, `--actor`, `--base`, and one `--student-file` for every student notebook.
