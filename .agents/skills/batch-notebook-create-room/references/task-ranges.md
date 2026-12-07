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
- Treat both `start_cell_id` and `end_cell_id` as inclusive.
- Put entries in base-notebook order and never overlap them.
- Use a finite non-negative number for `points`.
- Include only scored leaf tasks. For `Task 4 (4 points)` containing `4.1 (3 points)` and `4.2 (1 point)`, create two entries worth `3` and `1`; do not create a third entry for Task 4.
- Do not infer a boundary or score when the notebook and prompt leave it ambiguous. Ask the user.
- Always write `end_cell_id`; do not use legacy `cell_id` or `end_before_cell_id` fields.

The start cell normally contains the visible task heading. The end cell is the last base-notebook cell belonging to that leaf task, including answer placeholders or explanatory cells that should remain in its grading context.

