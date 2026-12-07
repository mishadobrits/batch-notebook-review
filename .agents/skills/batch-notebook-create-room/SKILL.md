---
name: batch-notebook-create-room
description: Create and open a Batch Notebook Review grading room from one base Jupyter notebook, completed student notebooks, and task point definitions. Use when the user asks to create, configure, prepare, or start a new grading room.
---

# Create a grading room

1. Obtain the base `.ipynb`, every completed student `.ipynb`, the grader display name, a room name, and the hosted Batch Notebook Review base URL. Ask only for missing inputs.
2. If the user has not already specified how to open the room, ask **"How would you like me to open the grading interface?"** before creating it. Offer these options in this order:
   1. **Open and prepare everything automatically (recommended):** open a fresh visible maximized Chromium window, prefill the grader name and invitation, select the exact base and student notebooks through browser automation, and open the grading workspace.
   2. **Open a prefilled room:** open a fresh visible maximized Chromium window from a link containing the grader name and invitation, but leave notebook file selection to the user.
   3. **Return a prefilled link only:** do not open a browser; provide the link containing the grader name and invitation plus exact notebook-selection instructions.
   Do not infer this preference.
3. Read [references/task-ranges.md](references/task-ranges.md). Run `scripts/task_ranges.py inspect --base BASE.ipynb` to see the normalized base-cell IDs.
4. Infer only unambiguous leaf tasks. If a parent task contains scored subtasks, create entries for the scored leaves only. Ask the user when points or boundaries are ambiguous.
5. Write `task_ranges.json`, then run `scripts/task_ranges.py validate --base BASE.ipynb --tasks task_ranges.json`.
6. Run:

   ```text
   python3 scripts/create_room.py --base-url BASE_URL --room-name ROOM_NAME --actor GRADER_NAME --base BASE.ipynb --students STUDENT.ipynb ... --tasks task_ranges.json --open-mode OPEN_MODE
   ```

   The helper keeps complete notebooks local. It sends only exact raw-file SHA-256 hashes and normalized cell IDs, types, and source text; outputs, execution counts, and notebook/cell metadata never cross the network.

   Map option 1 to `--open-mode automatic`, option 2 to `--open-mode prefilled`, and option 3 to `--open-mode instructions`. The helper passes the invitation to browser automation over standard input, not through the browser command line.

7. Report the returned room URL, administrator credential, and invitation exactly to the user.
8. Inspect the returned `interface` object. Report the room as ready for grading only when `fully_opened` is `true`. For options 2 and 3, return the `prefilled_room_url` and repeat the exact file-selection instructions. If option 1 returns `browser_failed`, do not claim success; report the failure and the returned prefilled-link fallback.

Derive each student name from the notebook filename by removing only the final `.ipynb` suffix. Never ask for a separate student-name mapping. If filenames or derived names collide, ask the user to rename the files.

Do not use the GitHub Pages standalone grader for this workflow. The hosted room URL must come from the user or the prompt.
