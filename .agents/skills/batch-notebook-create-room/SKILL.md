---
name: batch-notebook-create-room
description: Start a complete Batch Notebook Review grading scenario from a base notebook, student notebooks, and a scenario path or URL. Use when the user asks to start, prepare, configure, or open notebook grading.
---

# Create a grading room

Treat this one-line request as complete:

```text
Start the notebook grading scenario described in <path-or-url>.
```

Read the scenario/project instructions before taking workflow actions. Do not
ask the user to prepare `workspace.json`, an empty task-ranges file, or any
other setup file.

## Stage 1 — ask for paths and choices

Ask the user explicitly for:

1. The path to the base/assignment `.ipynb` notebook.
2. The paths to all student `.ipynb` notebooks.
3. Whether a `task_ranges.json` already exists. If it does, ask for its path;
   if it does not, explain that the agent will generate it from the base
   notebook.
4. Which server to use:
   - an already running grader-provided/VPS server, for which the user gives
     the URL; or
   - a local server, which the agent starts with the repository helper.
5. How would you like me to open the grading interface?
   - **Open and prepare everything automatically (recommended):** open a visible browser, fill the
     grader name and invitation, select the exact base and student notebooks,
     and open the workspace through browser automation;
   - **Open a prefilled room:** open a visible browser with the grader name and
     invitation filled, leaving file selection or joining to the user;
   - **Return a prefilled link only:** do not control a browser; return the URL
     with the grader name and invitation filled in.
6. Separately, how should I open the task-range review step?
   - **Open and prepare the review automatically (recommended):** start a visible
     Chromium browser through `review_task_ranges.mjs`, transfer the exact base
     notebook and `task_ranges.json` into the page's file inputs through
     ChromeDriver/WebDriver, and leave the review open for the user;
   - **Open the review manually:** open the canonical review page and let the
     user choose the base notebook and `task_ranges.json` in its file pickers.

Do not discover or guess the base/student paths from the scenario directory.
Ask for them even when the scenario contains plausible notebook files. The
automatic-browser choice is the user's permission to control the visible
browser. Do not infer this preference from the server choice, and do not
conflate the two choices.

## Stage 2 — generate and approve task ranges

If the user supplied `task_ranges.json`, use that exact file instead of generating another one. Do not overwrite or silently revise it. Validate it with:

```text
python3 .agents/skills/batch-notebook-create-room/scripts/task_ranges.py validate \
  --base BASE.ipynb --tasks task_ranges.json
```

If no file exists, inspect the normalized base cells:

```text
python3 .agents/skills/batch-notebook-create-room/scripts/task_ranges.py inspect \
  --base BASE.ipynb
```

Generate a non-empty `task_ranges.json` from the base notebook itself. Use its
headings, Markdown text, comments, assignment descriptions, and point values.
Do not request a separate rubric when the assignment is contained in the base
notebook. Infer only unambiguous scored leaf tasks; ask the user about an
ambiguous boundary or point value. Save the generated JSON in the scenario or
project workspace, never in `/tmp`, then validate it before opening any review
page.

Range boundaries are inclusive. `start_cell_id` is the first included cell and
`end_cell_id` is the last included cell. Never treat `end_cell_id` as an
exclusive boundary or put the first cell of the next task there. For a range
covering cells N through M, write N as `start_cell_id` and M as
`end_cell_id`; cells N, …, M are all included.

For an agent-generated file, optionally render `task_ranges.preview.html`.
Attach `task_ranges.preview.html` to the chat only as supplemental context.
This preview is never a replacement for the interactive review.

Regardless of whether `task_ranges.json` was supplied by the user or generated
by the agent, always open the interactive review interface after the file has
been validated. Load both the base notebook and `task_ranges.json` into it.
The user must review/edit the ranges and press **Confirm task ranges**. A file
attachment, JSON validation, rendered HTML preview, or saying that the file
looks correct is not confirmation. Do not attach `task_ranges.json` as the
requested action instead of opening the interface.

This is a hard sequencing gate: do not open any browser page, web preview, or
room URL for task-range review before the validated base notebook and
`task_ranges.json` are ready. A local JSON file cannot populate the review page
by itself. If the user chooses manual review, open the review page only after
both files are ready; it must show file pickers for the user to select the base
notebook and `task_ranges.json`.

The interface must show the rendered base notebook and every proposed range.
The user must be able to:

- click the first included cell and then the last included cell of a task; the
  second click is inclusive, not the first cell after the range;
- edit maximum points;
- add or remove tasks;
- see Markdown, LaTeX, and cell-range anchors correctly;
- press **Confirm task ranges**.

Do not create the room, open the main grader, or claim that review is complete
until the user has confirmed the ranges. Never use `--auto-confirm`, even
though the helper retains that legacy option for tests.

Use the repository review helper when automatic review browser control is selected:

```text
node project/private-code/review_task_ranges.mjs \
  --url WORKSPACE_SERVER_URL \
  --base BASE.ipynb \
  --tasks task_ranges.json \
  --output task_ranges.confirmed.json
```

When using the local multi-notebook room server, its printed URL ends in
`/rooms/`. Pass that URL to the helper unchanged, including the `/rooms/`
path. The canonical review URL is therefore
`http://HOST:PORT/rooms/task-ranges-review.html`; never construct
`http://HOST:PORT/task-ranges-review.html`. Do not open the review URL through
a separate browser/web-preview action: this helper selects the canonical URL,
transfers both files, and opens the visible browser page.

For automatic review browser control, this command is mandatory and the helper must
remain running while the user edits the ranges and confirms them. Do not
navigate directly to the bare URL in automatic review mode. If the user explicitly
chooses manual review, open the same canonical URL after validation and tell
them to select both files in the page; do not use the helper in that mode.
The manual page must not be a blank waiting screen. If it shows the old
“Waiting for the grading agent to select the files…” state, use the updated
review page or diagnose the server/assets instead of asking the user to
confirm an empty page.

The helper verifies that both files are readable before opening Chromium, and
the browser validates their contents after WebDriver selects them. The user
must never see a waiting review page while generation is still incomplete.

## Stage 3 — choose the server and open the room

For a selected VPS/grader-provided server, use the URL supplied by the user.
For a local server, start:

```text
python3 project/private-code/start_local_grading_room.py
```

It chooses a free port by default and does not kill unrelated processes. Keep
the selected server running.

Only after task ranges are confirmed, create the room with the existing
portable helper:

```text
python3 .agents/skills/batch-notebook-create-room/scripts/create_room.py \
  --base-url BASE_URL \
  --room-name ROOM_NAME \
  --actor GRADER_NAME \
  --base BASE.ipynb \
  --students STUDENT.ipynb ... \
  --tasks task_ranges.confirmed.json \
  --open-mode automatic|prefilled|instructions
```

The three executable choices are `--open-mode automatic`, `--open-mode prefilled`, and `--open-mode instructions`. Do not create the room until the
user explicitly approves the confirmed task ranges. Do not create the room until the user explicitly approves.

In automatic mode, use `project/private-code/open_grading_room.mjs` or an
equivalent permitted Selenium/CDP controller. Select both the base notebook
and every student notebook; do not ask the user to repeat the file-picker
steps. Verify that one base and one column per student are visible before
reporting success.

In prefilled mode, open the prepared URL and stop at the user's join/file
selection step. In link-only mode, return the prepared URL and exact file
selection instructions without controlling a browser.

Credential handoff is part of completing room creation. In the current user
chat, return every per-room secret produced by `create_room.py`, including the
room invitation, administrator credential, and prefilled room link. If the
chat surface or a security concern makes inline secret text undesirable, write
all of those values to a dedicated UTF-8 file with mode `0600` and attach or
link that file in the chat instead. Do not omit the invitation or refuse the
handoff merely because the values are secrets. The permission applies only to
this direct user handoff: never copy secrets into a repository, issue, log,
command history, screenshot, notebook, or unrelated/public channel.

After task-range confirmation, do not promise that grading automatically
continues in the same turn. Report that the review gate is complete and wait
for the next user message when the workflow requires a separate continuation.

Never use the GitHub Pages standalone grader for this workflow. The server URL
must be supplied by the user or started locally by the agent after the user
chooses the local-server option.
