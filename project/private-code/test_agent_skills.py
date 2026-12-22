#!/usr/bin/env python3
"""Integration tests for the portable Batch Notebook Review skills."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import shutil
import sys
import tempfile
import threading
import unittest
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path


REPOSITORY = Path(__file__).resolve().parents[2]
CREATE_SCRIPTS = REPOSITORY / ".agents/skills/batch-notebook-create-room/scripts"
JOIN_SCRIPTS = REPOSITORY / ".agents/skills/batch-notebook-join-room/scripts"
CONTROL_SCRIPTS = REPOSITORY / ".agents/skills/batch-notebook-control-room/scripts"


def load_module(alias: str, path: Path):
    """Load a skill script without claiming its generic filename globally."""
    spec = importlib.util.spec_from_file_location(alias, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[alias] = module
    spec.loader.exec_module(module)
    return module


original_path = sys.path[:]
try:
    sys.path[:0] = [str(scripts) for scripts in (CREATE_SCRIPTS, JOIN_SCRIPTS, Path(__file__).parent)]
    import create_room  # noqa: E402
    import join_room  # noqa: E402
    import render_task_ranges  # noqa: E402
    import task_ranges  # noqa: E402
    from multi_notebook_grader_server import RoomStore, make_handler  # noqa: E402
finally:
    sys.path[:] = original_path

room_control = load_module("batch_notebook_control_room", CONTROL_SCRIPTS / "room_control.py")


def notebook(cells):
    return {"cells": cells, "metadata": {}, "nbformat": 4, "nbformat_minor": 5}


def cell(cell_id, source, cell_type="markdown"):
    value = {"cell_type": cell_type, "metadata": {}, "source": source}
    if cell_id is not None:
        value["id"] = cell_id
    if cell_type == "code":
        value.update({"execution_count": None, "outputs": []})
    return value


class TaskRangeTests(unittest.TestCase):
    def test_normalization_matches_server_rules_and_inclusive_ranges(self):
        cells = task_ranges.normalized_cells(notebook([
            cell("task-4-1", "## 4.1 (3 points)"),
            cell("duplicate", "answer 4.1", "code"),
            cell("duplicate", "## 4.2 (1 point)"),
            cell(None, "answer 4.2", "code"),
        ]))
        self.assertEqual(cells[0]["id"], "task-4-1")
        self.assertEqual(cells[1]["id"], "duplicate")
        self.assertRegex(cells[2]["id"], r"^[0-9a-f]{8}$")
        self.assertRegex(cells[3]["id"], r"^[0-9a-f]{8}$")
        leaves = [
            {"start_cell_id": cells[0]["id"], "end_cell_id": cells[1]["id"], "points": 3},
            {"start_cell_id": cells[2]["id"], "end_cell_id": cells[3]["id"], "points": 1},
        ]
        self.assertEqual(sum(item["points"] for item in task_ranges.validate_tasks(cells, leaves)), 4)
        single = [{"start_cell_id": cells[0]["id"], "end_cell_id": cells[0]["id"], "points": 3}]
        self.assertEqual(task_ranges.validate_tasks(cells, single)[0]["end_cell_id"], cells[0]["id"])

    def test_rejects_overlaps_reversed_ranges_legacy_fields_and_ambiguous_points(self):
        cells = task_ranges.normalized_cells(notebook([cell("a", "A"), cell("b", "B"), cell("c", "C")]))
        invalid = [
            [
                {"start_cell_id": "a", "end_cell_id": "b", "points": 1},
                {"start_cell_id": "b", "end_cell_id": "c", "points": 1},
            ],
            [{"start_cell_id": "b", "end_cell_id": "a", "points": 1}],
            [{"start_cell_id": "a", "end_cell_id": "a", "points": "unclear"}],
            [{"cell_id": "a", "end_cell_id": "a", "points": 1}],
        ]
        for tasks in invalid:
            with self.subTest(tasks=tasks), self.assertRaises(task_ranges.TaskRangeError):
                task_ranges.validate_tasks(cells, tasks)

    def test_task_ranges_convert_to_readonly_cell_range_notes(self):
        cells = task_ranges.normalized_cells(notebook([
            cell("task-1", "# 1. First task"),
            cell("answer-1", "answer = None", "code"),
            cell("task-2", "# 2. Second task"),
        ]))
        notes = task_ranges.task_notes(cells, [
            {"start_cell_id": "task-1", "end_cell_id": "answer-1", "points": 3},
            {"start_cell_id": "task-2", "end_cell_id": "task-2", "points": 1},
        ])
        self.assertEqual(len(notes), 2)
        self.assertEqual(notes[0]["header"], "3 points")
        self.assertIn("Task range 1: 1. First task", notes[0]["comment"])
        self.assertIn("Inclusive notebook cells 1–2", notes[0]["comment"])
        self.assertEqual(notes[0]["anchors"], [{
            "target": "cell_range", "start_cell_id": "task-1", "end_cell_id": "answer-1",
        }])
        self.assertEqual(notes[1]["runtime_note_id"], "task-range-preview-2")


class CreateRoomHelperTests(unittest.TestCase):
    def test_room_index_url_is_accepted_as_the_hosted_base_url(self):
        self.assertEqual(
            create_room.clean_base_url("https://grader.example.test:9443/rooms/"),
            "https://grader.example.test:9443",
        )


class SkillIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.base = self.write_notebook("base.ipynb", [
            cell("task-1", "# 1. First task"),
            cell("base-answer", "answer = None", "code"),
            cell("task-2", "# 2. Second task"),
            cell("base-answer-2", "answer_2 = None", "code"),
        ])
        self.student_a = self.write_notebook("Анна Смирнова.ipynb", [
            cell("task-1", "# 1. First task"),
            cell("student-answer", "answer = 1", "code"),
        ])
        self.student_b = self.write_notebook("student_two.ipynb", [
            cell("task-1", "# 1. First task"),
            cell("student-answer", "answer = 2", "code"),
        ])
        self.tasks = self.root / "task_ranges.json"
        self.tasks.write_text(json.dumps([
            {"start_cell_id": "task-1", "end_cell_id": "base-answer", "points": 3},
            {"start_cell_id": "task-2", "end_cell_id": "base-answer-2", "points": 1},
        ]), encoding="utf-8")
        self.store = RoomStore(self.root / "rooms.sqlite3", "s" * 64)
        handler = make_handler(self.store, REPOSITORY / "project/docs", secure_cookies=False)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.temp.cleanup()

    def write_notebook(self, name, cells):
        path = self.root / name
        path.write_text(json.dumps(notebook(cells), ensure_ascii=False), encoding="utf-8")
        return path

    def create(self):
        return create_room.run(argparse.Namespace(
            base_url=self.base_url,
            room_name="Portable skill test",
            actor="Reviewer A",
            base=str(self.base),
            students=[str(self.student_a), str(self.student_b)],
            tasks=str(self.tasks),
            timeout=5.0,
        ))

    def control_args(self, created, command, **values):
        common = dict(
            room_url=created["room_url"], invitation=created["invitation"], actor="Reviewer A",
            base=str(self.base), student_file=[str(self.student_a), str(self.student_b)], timeout=5.0,
            command=command,
        )
        common.update(values)
        return argparse.Namespace(**common)

    def test_filename_names_unicode_spaces_and_duplicate_rejection(self):
        (_base, students) = create_room.notebook_inputs(
            str(self.base), [str(self.student_a), str(self.student_b)]
        )
        self.assertEqual([item[0] for item in students], ["Анна Смирнова", "student_two"])
        other = self.root / "other"
        other.mkdir()
        duplicate = other / self.student_b.name
        duplicate.write_bytes(self.student_b.read_bytes())
        with self.assertRaisesRegex(create_room.CreateRoomError, "rename"):
            create_room.notebook_inputs(str(self.base), [str(self.student_b), str(duplicate)])

    def test_creation_clients_keep_complete_notebooks_local(self):
        large_output = "PRIVATE-OUTPUT-" + ("x" * (4 * 1024 * 1024))
        path = self.write_notebook("large-output.ipynb", [{
            **cell("answer", "answer = 42", "code"),
            "execution_count": 999,
            "outputs": [{"output_type": "stream", "text": large_output}],
            "metadata": {"private": True},
        }])
        raw = path.read_bytes()
        compact = create_room.notebook_manifest(path, raw)
        encoded = json.dumps(compact, ensure_ascii=False).encode("utf-8")
        self.assertEqual(compact["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertLess(len(encoded), 1024)
        self.assertNotIn(b"PRIVATE-OUTPUT", encoded)
        self.assertNotIn(b"execution_count", encoded)
        self.assertNotIn(b"metadata", encoded)

        browser_source = (REPOSITORY / "project/docs/multi-notebook-rooms.js").read_text(encoding="utf-8")
        self.assertNotIn("content_base64", browser_source)
        self.assertIn("base: notebookManifest(baseRecord)", browser_source)

    def test_task_range_notes_render_to_readonly_html(self):
        if not shutil.which("node"):
            self.skipTest("Node.js is required for the task-range preview renderer")
        notes_path = self.root / "task_ranges.preview.notes.json"
        cells = task_ranges.normalized_cells(task_ranges.load_notebook(str(self.base)))
        notes = task_ranges.task_notes(cells, task_ranges.load_tasks(str(self.tasks)))
        task_ranges.write_notes(str(notes_path), notes)
        output = self.root / "task_ranges.preview.html"
        result = render_task_ranges.run(argparse.Namespace(
            base=str(self.base), notes=str(notes_path), output=str(output), renderer="",
        ))
        self.assertTrue(result["readonly_notes"])
        rendered = output.read_text(encoding="utf-8")
        self.assertIn("Verify task ranges", rendered)
        self.assertIn("Task range 1", rendered)
        self.assertIn('"allowNotes":false', rendered)

    def test_create_join_and_all_control_operations(self):
        created = self.create()
        self.assertIn("administrator_credential", created)
        self.assertIn("invitation", created)
        manifest = self.store.admin_manifest(created["room_id"])
        self.assertEqual(
            [item["student_name"] for item in manifest["notebooks"][1:]],
            ["Анна Смирнова", "student_two"],
        )
        joined = join_room.run(argparse.Namespace(
            room_url=created["room_url"], invitation=created["invitation"], actor="Reviewer A",
            base=str(self.base), students=[str(self.student_a), str(self.student_b)], timeout=5.0,
        ))
        self.assertTrue(joined["verified"])
        workspace = room_control.run(self.control_args(created, "workspace"))
        self.assertEqual(len(workspace["submissions"]), 2)
        task_id = workspace["tasks"][0]["id"]

        note_payload = self.root / "note.json"
        note_payload.write_text(json.dumps({
            "header": "Review", "comment": "- Use `answer` consistently",
            "anchors": [{"target": "cell", "cell_id": "student-answer", "substring": "answer", "occurrence": 0}],
        }), encoding="utf-8")
        note = room_control.run(self.control_args(
            created, "note-create", student=str(self.student_a), note_id=None, payload=str(note_payload)
        ))
        note_id = note["id"]
        note_payload.write_text(json.dumps({
            "header": "Updated", "comment": "- Keep `answer` numeric",
            "anchors": [{"target": "cell", "cell_id": "student-answer", "substring": "answer", "occurrence": 0}],
        }), encoding="utf-8")
        updated = room_control.run(self.control_args(
            created, "note-update", student=str(self.student_a), note_id=note_id, payload=str(note_payload)
        ))
        self.assertEqual(updated["version"], 2)
        deleted = room_control.run(self.control_args(
            created, "note-delete", student=str(self.student_a), note_id=note_id
        ))
        self.assertTrue(deleted["deleted"])

        grade_payload = self.root / "grade.json"
        grade_payload.write_text(json.dumps({"grade": 2, "comment": "Partial credit"}), encoding="utf-8")
        task_grade = room_control.run(self.control_args(
            created, "task-grade-set", student=str(self.student_a), task_id=task_id, payload=str(grade_payload)
        ))
        self.assertEqual(task_grade["grade"]["grade"], 2)
        self.assertTrue(room_control.run(self.control_args(
            created, "task-grade-delete", student=str(self.student_a), task_id=task_id
        ))["deleted"])

        grade_payload.write_text(json.dumps({"grade": 3, "maximum": 4, "comment": "Overall"}), encoding="utf-8")
        whole = room_control.run(self.control_args(
            created, "notebook-grade-set", student=str(self.student_a), payload=str(grade_payload)
        ))
        self.assertEqual(whole["grade"]["grade"], 3)
        self.assertTrue(room_control.run(self.control_args(
            created, "notebook-grade-delete", student=str(self.student_a)
        ))["deleted"])

    def test_agent_can_set_shared_viewpoint(self):
        created = self.create()
        result = room_control.run(self.control_args(
            created, "viewpoint", student=str(self.student_a), position='{"logicalIndex": 12, "progress": 0.25}'
        ))
        self.assertEqual(result["viewpoint"]["logicalIndex"], 12)
        workspace = room_control.run(self.control_args(created, "workspace"))
        self.assertEqual(workspace["viewpoint"]["submission_handle"], workspace["submissions"][0])
        self.assertEqual(workspace["viewpoint"]["progress"], 0.25)

    def test_concurrent_conflict_inactive_room_and_new_session(self):
        created = self.create()
        client = room_control.RoomClient(self.control_args(created, "workspace"))
        handle = client.handle(str(self.student_a))
        note_id = str(uuid.uuid4())
        suffix = f"submissions/{room_control.quoted(handle)}/notes/{note_id}"
        payload = {"note": {
            "runtime_note_id": note_id, "comment": "first",
            "anchors": [{"target": "cell", "cell_id": "student-answer", "substring": "answer", "occurrence": 0}],
        }}
        first = client.api(suffix, "PUT", value=payload, condition="*")
        payload["note"]["comment"] = "newer work"
        client.api(suffix, "PUT", value=payload, condition=str(first["version"]))
        payload["note"]["comment"] = "stale work"
        with self.assertRaises(room_control.ControlError) as caught:
            client.api(suffix, "PUT", value=payload, condition=str(first["version"]))
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(caught.exception.detail["error"], "stale_write")
        self.assertEqual(caught.exception.detail["current"]["note"]["comment"], "newer work")

        # A session-required response triggers one in-memory access renewal.
        client.token = "expired-session-placeholder"
        self.assertEqual(client.workspace()["room"]["status"], "active")
        self.store.set_status(created["room_id"], "archived", "Owner")
        with self.assertRaises(room_control.ControlError) as inactive:
            client.api(suffix, "DELETE", condition="2")
        self.assertEqual(inactive.exception.status, 423)

    def interface_args(self, mode, *, headless=False, close=False):
        return argparse.Namespace(
            open_mode=mode,
            node=shutil.which("node") or "",
            browser=shutil.which("chromium") or shutil.which("google-chrome") or "",
            browser_timeout=30.0,
            headless_browser=headless,
            close_browser_after_ready=close,
        )

    def test_prefilled_link_and_manual_instructions(self):
        created = self.create()
        interface = create_room.open_interface(created, self.interface_args("instructions"))
        self.assertEqual(interface["status"], "link_ready")
        self.assertFalse(interface["opened"])
        parsed = create_room.urllib.parse.urlsplit(interface["prefilled_room_url"])
        self.assertFalse(parsed.query)
        linked = create_room.urllib.parse.parse_qs(parsed.fragment)
        self.assertEqual(linked["name"], ["Reviewer A"])
        self.assertEqual(linked["invitation"], [created["invitation"]])
        self.assertIn(str(self.base), interface["instructions"][0])
        self.assertIn(str(self.student_a), interface["instructions"][1])

    def test_automatic_browser_selection_opens_the_workspace(self):
        arguments = self.interface_args("automatic", headless=True, close=True)
        if not arguments.node or not arguments.browser:
            self.skipTest("Node.js and Chromium are required for the browser integration test")
        created = self.create()
        interface = create_room.open_interface(created, arguments)
        self.assertEqual(interface.get("status"), "room_opened", interface)
        self.assertTrue(interface.get("fully_opened"), interface)
        self.assertEqual(interface["selected_base_notebook"], str(self.base))
        self.assertEqual(interface["selected_student_notebooks"], [str(self.student_a), str(self.student_b)])

    def test_prefilled_browser_opens_without_selecting_files(self):
        arguments = self.interface_args("prefilled", headless=True, close=True)
        if not arguments.node or not arguments.browser:
            self.skipTest("Node.js and Chromium are required for the browser integration test")
        created = self.create()
        interface = create_room.open_interface(created, arguments)
        self.assertEqual(interface.get("status"), "prefilled_room_opened", interface)
        self.assertTrue(interface.get("opened"), interface)
        self.assertFalse(interface.get("fully_opened"), interface)
        self.assertIn(str(self.base), interface["instructions"][0])

    def test_browser_modes_are_executable_and_explicit(self):
        create_skill = (REPOSITORY / ".agents/skills/batch-notebook-create-room/SKILL.md").read_text()
        create_skill_flat = " ".join(create_skill.split())
        join_skill = (REPOSITORY / ".agents/skills/batch-notebook-join-room/SKILL.md").read_text()
        self.assertIn("How would you like me to open the grading interface?", create_skill)
        self.assertIn("Open and prepare everything automatically (recommended)", create_skill)
        self.assertIn("Open a prefilled room", create_skill)
        self.assertIn("Return a prefilled link only", create_skill)
        self.assertIn("Separately, how should I open the task-range review step?", create_skill)
        self.assertIn("Open and prepare the review automatically (recommended)", create_skill)
        self.assertIn("transfer the exact base", create_skill)
        self.assertIn("Open the review manually", create_skill)
        self.assertIn("--open-mode automatic", create_skill)
        self.assertIn("--open-mode prefilled", create_skill)
        self.assertIn("--open-mode instructions", create_skill)
        self.assertIn("Do not infer this preference", create_skill)
        self.assertIn("use that exact file instead of generating another one", create_skill)
        self.assertIn("Attach `task_ranges.preview.html` to the chat", create_skill)
        self.assertIn("Do not create the room until the user explicitly approves", create_skill)
        self.assertIn("return every per-room secret", create_skill_flat)
        self.assertIn("room invitation, administrator credential, and prefilled room link", create_skill_flat)
        self.assertIn("mode `0600`", create_skill_flat)
        self.assertIn("Do not omit the invitation or refuse the handoff", create_skill_flat)
        self.assertTrue((CREATE_SCRIPTS / "render_task_ranges.py").is_file())
        self.assertTrue((CREATE_SCRIPTS / "open_room.mjs").is_file())
        self.assertIn("fresh visible maximized browser window", join_skill)
        self.assertIn("explicitly said not to open", join_skill)
        self.assertIn("room URL", join_skill)

    def test_secret_handoff_policy_allows_direct_chat_or_mode_0600_attachment(self):
        create_skill = (REPOSITORY / ".agents/skills/batch-notebook-create-room/SKILL.md").read_text()
        agent_api = (REPOSITORY / "AGENT_API.md").read_text()
        security = (REPOSITORY / "SECURITY.md").read_text()
        create_skill_flat = " ".join(create_skill.split())
        agent_api_flat = " ".join(agent_api.split())
        security_flat = " ".join(security.split())
        self.assertIn("return every per-room secret", create_skill_flat)
        self.assertIn("current direct user chat is an authorized handoff channel", agent_api_flat)
        self.assertIn("include or attach every generated per-room secret", agent_api_flat)
        self.assertIn("current direct user chat is an authorized delivery channel", security_flat)
        self.assertIn("attached UTF-8 file with mode `0600`", security_flat)
        self.assertNotIn("or chat response", agent_api)


if __name__ == "__main__":
    unittest.main()
