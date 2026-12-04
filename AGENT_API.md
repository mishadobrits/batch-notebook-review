# Batch Notebook Review room API for agents

This guide is for grading agents that already have local copies of the notebooks. It covers the restricted grading API only. It does not grant access to student names, notebook names stored by the server, hashes stored by the server, or notebook sources stored by the server.

Default local service:

```text
http://127.0.0.1:4174
```

All examples below use these placeholders:

- `BASE_URL` — the service URL above;
- `ROOM_ID` — the UUID from the room-specific URL, `/rooms/<ROOM_ID>`;
- `INVITATION` — the room invitation shown after finalization;
- `AGENT_TOKEN` — the short-lived token returned by the access request;
- `HANDLE` — an opaque student-submission handle returned by the API;
- `TASK_ID` — a task ID returned by the API.

Never put an invitation or agent token in a repository, notebook, command history, screenshot, log, or chat response. Do not use the room-administrator credential. Agents need only the room ID, invitation, local notebook files, and a non-empty actor name.

## Prepare `task-ranges.json` for room setup

Use the **base notebook** to build a non-empty JSON array in notebook order. For each task, write the `start_cell_id` of its first cell (usually the heading), the **inclusive** `end_cell_id` of its last cell, and the maximum `points` as a non-negative number. Both IDs must resolve in the base notebook. Ranges may have gaps and must not overlap. For missing or duplicate cell IDs, use the fallback described in section 3.

For example, if the base cells are `task-one` (heading), `base-code` (answer), then `task-two` (next heading), the first task covers the first two cells:

```json
[
  {"start_cell_id": "task-one", "end_cell_id": "base-code", "points": 10}
]
```

When converting a standalone rubric, resolve its boundaries before writing the file. For `end_before_cell_id`, use the ID of the cell immediately preceding that boundary. For an implicit end, use the cell before the next task starts, or the final base cell for the last task.

The room server ignores `end_before_cell_id` and defaults a missing `end_cell_id` to `start_cell_id`. An unchanged heading can then trigger an automatic zero even when the answer below it has changed. Before finalizing the room, check that each range includes its intended answer cells. Equal endpoints are valid for a single-cell task.

## 1. Join a room

Joining is a two-factor check:

1. supply the room invitation;
2. prove possession of the exact complete notebook set.

Compute SHA-256 over the exact raw bytes of the base notebook and every student notebook. Do not hash parsed or re-serialized JSON. The list is order-independent, but duplicate hashes must be included the correct number of times.

Python example:

```python
from hashlib import sha256
from pathlib import Path

paths = [Path("base.ipynb"), Path("student_1.ipynb"), Path("student_2.ipynb")]
notebooks = [
    {
        "client_id": f"local-{index}",
        "name": path.name,
        "sha256": sha256(path.read_bytes()).hexdigest(),
    }
    for index, path in enumerate(paths)
]
```

Keep a private local map from each `client_id` to its path. Submit the full list:

```http
POST /api/v1/rooms/<ROOM_ID>/access
Authorization: Bearer <INVITATION>
Content-Type: application/json

{
  "actor": "Agent display name",
  "session_type": "agent",
  "notebooks": [
    {"client_id": "local-0", "name": "base.ipynb", "sha256": "<64 lowercase hex characters>"},
    {"client_id": "local-1", "name": "student_1.ipynb", "sha256": "<64 lowercase hex characters>"}
  ]
}
```

A successful response contains:

```json
{
  "room_id": "<ROOM_ID>",
  "actor": "Agent display name",
  "session_type": "agent",
  "token": "<AGENT_TOKEN>",
  "mappings": [
    {"client_id": "local-0", "role": "base"},
    {"client_id": "local-1", "role": "student", "submission_handle": "<HANDLE>"}
  ],
  "tasks": []
}
```

Use the returned mappings to associate opaque handles with local files. The server deliberately does not return student names, stored filenames, expected hashes, or sources. A hash failure always returns only `The current set of hashes is incorrect.` Do not attempt to discover which individual file matched.

Agent tokens expire after one hour. On `401 session_required`, repeat the access request with the invitation and complete hash multiset.

## 2. Read grading state

Send the agent token on every restricted request:

```http
Authorization: Bearer <AGENT_TOKEN>
```

Read the current workspace:

```http
GET /api/v1/rooms/<ROOM_ID>/workspace
```

The response contains:

- `room.sequence` — the latest change sequence;
- `tasks` — task IDs, ranges, titles, and point maxima;
- `submissions` — opaque handles;
- `notes`, `task_grades`, and `notebook_grades` — current versioned resources.

It does not contain student names, notebook names, notebook hashes, or notebook source cells.

Poll incremental changes using the last applied sequence:

```http
GET /api/v1/rooms/<ROOM_ID>/changes?after=<SEQUENCE>
```

Apply changes in sequence order. A deleted resource has `resource: null`. If local state is uncertain, fetch `/workspace` again instead of guessing.

## 3. Resolve note anchors locally

Agents resolve cell IDs and source text from their local notebook copies. Use the notebook cell's non-empty unique `id` field when present.

If an ID is absent or duplicates an earlier cell ID, reproduce the server's fallback ID:

1. join a list-valued `source` without separators;
2. form `cell_type + "\0" + source + "\0" + zero_based_cell_index + "\0" + salt`;
3. compute 32-bit FNV-1a over JavaScript UTF-16 code units;
4. format it as eight lowercase hexadecimal characters;
5. start `salt` at `0` and increment until the value is not already used and does not collide with any non-empty original cell ID.

Useful anchor forms are:

```json
{"target": "cell", "cell_id": "<CELL_ID>", "substring": "(6 баллов)", "occurrence": 0}
```

This highlights the first exact occurrence of the substring. For repeated text, increase `occurrence`, or use an exact half-open character range:

```json
{"target": "cell", "cell_id": "<CELL_ID>", "range": [12, 22]}
```

To anchor a whole cell or a contiguous range of cells, use:

```json
{"target": "cell_range", "start_cell_id": "<FIRST_CELL_ID>", "end_cell_id": "<LAST_CELL_ID>"}
```

For a single whole cell, set both IDs to the same value. Do not send a bare cell anchor without a substring or range when visible highlighting is expected.

A child note can point to another note in the same submission:

```json
{"target": "note", "parent_runtime_note_id": "<PARENT_NOTE_UUID>", "substring": "text in the parent note", "occurrence": 0}
```

Deleting a parent removes that parent anchor from children; a child with no remaining anchors is deleted by the server.

## 4. Create, edit, and delete notes

Generate a UUID for every new note. Creation requires `If-None-Match: *`:

```http
PUT /api/v1/rooms/<ROOM_ID>/submissions/<HANDLE>/notes/<NOTE_UUID>
Authorization: Bearer <AGENT_TOKEN>
Content-Type: application/json
If-None-Match: *

{
  "note": {
    "runtime_note_id": "<NOTE_UUID>",
    "header": "Optional heading",
    "comment": "The note text",
    "anchors": [
      {"target": "cell", "cell_id": "<CELL_ID>", "substring": "selected text", "occurrence": 0}
    ]
  }
}
```

`note.comment` supports Markdown and KaTeX-compatible LaTeX. Use `$...$` for inline math and `$$...$$` for display math. For example:

```json
{
  "comment": "Use **instance normalization** here.\n\nInline formula: $L_1 = |x-y|$.\n\nDisplay formula:\n\n$$L_{cyc} = |F(G(x)) - x|$$"
}
```

The comment must still be valid JSON. Escape backslashes in LaTeX commands, for example write `\\lambda` in the JSON string to produce `\lambda` in the rendered comment. Comment formatting does not change note anchoring: anchors still refer to exact notebook source or output text, or to text in a parent note.

The response includes `version` and an `ETag`. To edit, send the complete replacement note and the current version:

```http
PUT /api/v1/rooms/<ROOM_ID>/submissions/<HANDLE>/notes/<NOTE_UUID>
If-Match: "<VERSION>"
```

To delete:

```http
DELETE /api/v1/rooms/<ROOM_ID>/submissions/<HANDLE>/notes/<NOTE_UUID>
If-Match: "<VERSION>"
```

Include the bearer token on both requests. A `409 stale_write` response contains the authoritative resource in `current`. Reconcile it with the intended change; never overwrite it by blindly retrying with the newer version.

## 5. Create, edit, and delete grades

Task-grade endpoint:

```text
/api/v1/rooms/<ROOM_ID>/submissions/<HANDLE>/task-grades/<TASK_ID>
```

Whole-notebook-grade endpoint:

```text
/api/v1/rooms/<ROOM_ID>/submissions/<HANDLE>/notebook-grade
```

Create a task grade with `PUT`, `If-None-Match: *`, and:

```json
{"grade": 3, "comment": "Optional explanation"}
```

The grade must be between zero and the task's `points`. Edit with `If-Match: "<VERSION>"`; delete with the same `If-Match` header and `DELETE`.

Create a whole-notebook grade with:

```json
{"grade": 8, "maximum": 10, "comment": "Optional explanation"}
```

Manual task grades and a whole-notebook grade are mutually exclusive. To intentionally replace existing manual task grades while creating a whole-notebook grade, add:

```json
{"replace_task_grades": true}
```

To intentionally replace a whole-notebook grade while creating a manual task grade, add:

```json
{"replace_notebook_grade": true}
```

These transitions are transactional. Do not set either replacement flag unless the requested grading action explicitly changes the grading mode. Automatic zero task grades are preserved according to server rules.

## 6. Concurrency and error handling

- `If-None-Match: *` is mandatory when creating a resource.
- `If-Match: "<VERSION>"` is mandatory when editing or deleting one.
- On `409 stale_write`, use `current` as the authoritative state and ask for guidance if reconciliation changes the user's intent.
- On `409 grade_mode_conflict`, do not switch grading modes unless explicitly instructed.
- On `401`, reacquire an agent token; do not ask for an administrator credential.
- On `403 hash_mismatch`, re-check the complete raw-byte hash multiset locally. The server will not identify the mismatch.
- On `423 room_inactive`, stop mutations. An administrator must restore or activate the room.
- Preserve UUIDs, opaque handles, task IDs, versions, and sequence numbers exactly as returned.
- Treat retries as potentially duplicated operations. A client-generated note UUID plus conditional headers makes note creation safe.

## 7. Minimum handoff an agent needs

Provide the agent with:

1. the room-specific URL or room ID;
2. the room invitation;
3. local paths to the base notebook and every student notebook;
4. the actor display name to record in the audit history;
5. the precise requested note or grade change.

The agent should report which opaque handles were changed and the resulting versions, without exposing secrets or administrator-only room data.

## 8. Restricted boundary

Agents must not call administrator endpoints. In particular, do not call paths containing `/admin/`, do not request the room-administrator credential, and do not attempt to retrieve student names, stored notebook names, expected hashes, or server-stored sources. Use only the local notebook copies and the restricted endpoints documented above.
