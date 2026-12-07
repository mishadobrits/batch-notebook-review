---
name: batch-notebook-join-room
description: Verify and open an existing Batch Notebook Review grading room with its invitation and exact local notebook set. Use when the user asks to join, enter, open, or resume an existing grading room in a browser.
---

# Join a grading room

1. Obtain the room URL, invitation, grader display name, exact base `.ipynb`, and every exact student `.ipynb`. Ask only for missing inputs.
2. Verify the complete notebook set before opening the browser:

   ```text
   python3 scripts/join_room.py --room-url ROOM_URL --invitation INVITATION --actor GRADER_NAME --base BASE.ipynb --students STUDENT.ipynb ...
   ```

3. Unless the user explicitly said not to open the room, open the clean room URL in a fresh visible maximized browser window.
4. Enter the grader name and invitation, select the exact base and student notebooks, and activate **Verify notebooks and open room**.
5. When browser control cannot complete a file picker, leave the page open and tell the user which exact files remain to be selected. When browser control is unavailable, provide the room URL and concise manual steps.
6. Report whether the room is fully open or name the single remaining user action.

Do not substitute, re-save, or normalize notebook files: room access verifies their exact bytes.

