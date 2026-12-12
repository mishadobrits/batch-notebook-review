# Task ranges JSON

Create a non-empty JSON array in notebook order. Every entry has exactly the task's first cell, inclusive last cell, and maximum score:

```json
[
  {
    "start_cell_id": "task-1-heading",
    "end_cell_id": "task-1-last-answer-cell",
    "points": 3
  }
]
```

## Rules

- Take IDs from the normalized base notebook reported by `task_ranges.py inspect`.
- Treat both `start_cell_id` and `end_cell_id` as inclusive. `end_cell_id` is
  the last cell in the task, never an exclusive boundary or the first cell of
  the next task. A range from N through M includes every cell N, …, M.
- Put entries in base-notebook order and never overlap them.
- Use a finite non-negative number for `points`.
- Include only scored leaf tasks. For `Task 4 (4 points)` containing `4.1 (3 points)` and `4.2 (1 point)`, create two entries worth `3` and `1`; do not create a third entry for Task 4.
- Do not infer a boundary or score when the notebook and prompt leave it ambiguous. Ask the user.
- Always write `end_cell_id`; do not use legacy `cell_id` or `end_before_cell_id` fields.

The start cell normally contains the visible task heading. The end cell is the last base-notebook cell belonging to that leaf task, including answer placeholders or explanatory cells that should remain in its grading context.

After generating the file, or after receiving an existing file from the user,
open the repository task-range review interface with the rendered base
notebook. Existing `task_ranges.json` files require the same review; they are
not considered approved merely because they validate. The reviewer must be
able to edit boundaries and points, add or remove tasks, inspect
Markdown/LaTeX and cell-range braces, and press **Confirm task ranges**. A
JSON attachment or rendered HTML preview does not replace this interaction.
Do not create the grading room before that confirmation; the legacy
`--auto-confirm` helper option is not part of this workflow.

Always launch this page through `project/private-code/review_task_ranges.mjs`.
For the local multi-notebook room server, preserve the server's `/rooms/`
prefix: the canonical page is `/rooms/task-ranges-review.html`, not the root
`/task-ranges-review.html`. Let the helper open it and transfer the files.
Do not open the bare `task-ranges-review.html` URL: it intentionally waits for
the grading agent to transfer the notebook and ranges via browser automation.
