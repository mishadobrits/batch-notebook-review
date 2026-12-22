#!/usr/bin/env python3

import contextlib
import hashlib
import http.client
import io
import json
import tempfile
import threading
import unittest
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path

from multi_notebook_grader_server import (
    ApiError,
    HASH_MISMATCH_MESSAGE,
    RoomStore,
    fnv1a,
    make_handler,
    normalized_cells,
)
from room_control import request_viewpoint


def notebook_bytes(*cells):
    return json.dumps({"cells": list(cells), "metadata": {"discard": True}, "nbformat": 4, "nbformat_minor": 5}).encode()


def notebook_manifest(name, raw):
    notebook = json.loads(raw.decode())
    cells = normalized_cells(notebook, name)
    return {
        "notebook_name": name,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "cells": [
            {"id": cell["id"], "cell_type": cell["cell_type"], "source": cell["source"]}
            for cell in cells
        ],
    }


class RoomFixture:
    def __init__(self, case):
        self.case = case
        self.temp = tempfile.TemporaryDirectory()
        self.store = RoomStore(Path(self.temp.name) / "rooms.sqlite3", "s" * 64)
        self.base = notebook_bytes(
            {"id": "task-one", "cell_type": "markdown", "source": "# 1. First task", "outputs": [{"secret": "discard"}]},
            {"id": "base-code", "cell_type": "code", "source": ["print('base')\n"], "execution_count": 99},
            {"id": "raw-cell", "cell_type": "raw", "source": "must not be retained"},
        )
        self.student_a = notebook_bytes(
            {"id": "task-one", "cell_type": "markdown", "source": "# 1. First task"},
            {"id": "student-code", "cell_type": "code", "source": "print('a')\n", "outputs": [{"text": "private output"}]},
        )
        self.student_b = notebook_bytes(
            {"id": "task-one", "cell_type": "markdown", "source": "# 1. First task"},
            {"id": "student-code", "cell_type": "code", "source": "print('b')\n"},
        )
        self.room = self.store.create_room("Algorithms")
        self.note_id = str(uuid.uuid4())
        self.store.setup_room(self.room["id"], {
            "base": notebook_manifest("base.ipynb", self.base),
            "students": [
                {
                    "student_name": "Alice", **notebook_manifest("alice.ipynb", self.student_a),
                    "notes": [{
                        "runtime_note_id": self.note_id, "header": "Initial", "comment": "Check",
                        "anchors": [{"target": "cell", "cell_id": "student-code"}],
                    }],
                },
                {"student_name": "Bob", **notebook_manifest("bob.ipynb", self.student_b)},
            ],
            "tasks": [{"start_cell_id": "task-one", "end_cell_id": "base-code", "points": 10}],
        }, "Owner")
        self.finalized = self.store.finalize_room(self.room["id"], "Owner")

    def access(self, kind="agent", actor="Grader"):
        files = [
            ("base", "base.ipynb", self.base),
            ("a", "alice.ipynb", self.student_a),
            ("b", "bob.ipynb", self.student_b),
        ]
        return self.store.access(self.room["id"], self.finalized["invitation"], {
            "actor": actor, "session_type": kind,
            "notebooks": [
                {"client_id": client_id, "name": name, "sha256": hashlib.sha256(raw).hexdigest()}
                for client_id, name, raw in files
            ],
        })

    def close(self):
        self.temp.cleanup()


class RoomStoreTests(unittest.TestCase):
    def setUp(self):
        self.fx = RoomFixture(self)

    def tearDown(self):
        self.fx.close()

    def test_persistent_draft_and_private_manifest(self):
        draft = self.fx.store.create_room("Persistent draft")
        reopened = RoomStore(self.fx.store.database_path, "s" * 64)
        rooms = reopened.list_rooms()["rooms"]
        self.assertIn((draft["id"], "draft"), {(item["id"], item["status"]) for item in rooms})
        manifest = self.fx.store.admin_manifest(self.fx.room["id"])
        self.assertEqual([item["student_name"] for item in manifest["notebooks"][1:]], ["Alice", "Bob"])
        self.assertEqual([item["notebook_name"] for item in manifest["notebooks"]], ["base.ipynb", "alice.ipynb", "bob.ipynb"])
        self.assertEqual(manifest["notebooks"][0]["sha256"], hashlib.sha256(self.fx.base).hexdigest())
        cell_types = [cell["cell_type"] for cell in manifest["notebooks"][0]["cells"]]
        self.assertEqual(cell_types, ["markdown", "code"])
        dumped = json.dumps(manifest)
        self.assertNotIn("must not be retained", dumped)
        self.assertNotIn("private output", dumped)
        self.assertNotIn("execution_count", dumped)

    def test_cell_id_hash_matches_javascript_utf16(self):
        # Node/JavaScript FNV-1a over UTF-16 code units for "🙂".
        self.assertEqual(fnv1a("🙂"), "8d31631e")
        cells = normalized_cells({"cells": [{"cell_type": "code", "source": "print('🙂')"}]}, "notebook")
        self.assertRegex(cells[0]["id"], r"^[0-9a-f]{8}$")

    def test_manifest_is_immutable_after_finalization(self):
        with self.assertRaises(ApiError) as caught:
            self.fx.store.setup_room(self.fx.room["id"], {}, "Owner")
        self.assertEqual(caught.exception.status, 400)  # malformed data is rejected before touching storage
        manifest = self.fx.store.admin_manifest(self.fx.room["id"])
        payload = {
            "base": notebook_manifest("base.ipynb", self.fx.base),
            "students": [{"student_name": "Alice", **notebook_manifest("alice.ipynb", self.fx.student_a)}],
            "tasks": [{"start_cell_id": "task-one", "end_cell_id": "base-code", "points": 10}],
        }
        with self.assertRaises(ApiError) as caught:
            self.fx.store.setup_room(self.fx.room["id"], payload, "Owner")
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(self.fx.store.admin_manifest(self.fx.room["id"]), manifest)

    def test_non_finite_points_and_grades_are_rejected(self):
        room = self.fx.store.create_room("Invalid numbers")
        payload = {
            "base": notebook_manifest("base.ipynb", self.fx.base),
            "students": [{"student_name": "Alice", **notebook_manifest("alice.ipynb", self.fx.student_a)}],
            "tasks": [{"start_cell_id": "task-one", "end_cell_id": "base-code", "points": float("inf")}],
        }
        with self.assertRaises(ApiError) as caught:
            self.fx.store.setup_room(room["id"], payload, "Owner")
        self.assertEqual(caught.exception.status, 400)

        with self.assertRaises(ApiError) as caught:
            self.fx.store._clean_grade({"grade": float("nan")}, maximum=10, task=True)
        self.assertEqual(caught.exception.status, 400)

    def test_exact_hash_multiset_and_generic_failure(self):
        access = self.fx.access()
        self.assertEqual({item["role"] for item in access["mappings"]}, {"base", "student"})
        bad_hashes = [{"client_id": "x", "name": "x.ipynb", "sha256": "0" * 64}]
        with self.assertRaises(ApiError) as caught:
            self.fx.store.access(self.fx.room["id"], self.fx.finalized["invitation"], {
                "actor": "Grader", "session_type": "agent", "notebooks": bad_hashes,
            })
        self.assertEqual(str(caught.exception), HASH_MISMATCH_MESSAGE)
        self.assertEqual(caught.exception.extra, {})

    def test_duplicate_hash_counts_are_required(self):
        temp = tempfile.TemporaryDirectory()
        try:
            store = RoomStore(Path(temp.name) / "duplicates.sqlite3", "s" * 64)
            raw = notebook_bytes({"id": "one", "cell_type": "code", "source": "1"})
            room = store.create_room("Duplicates")
            store.setup_room(room["id"], {
                "base": notebook_manifest("base.ipynb", raw),
                "students": [{"student_name": "Same", **notebook_manifest("same.ipynb", raw)}],
                "tasks": [{"start_cell_id": "one", "points": 1}],
            }, "Owner")
            invitation = store.finalize_room(room["id"], "Owner")["invitation"]
            one = {"client_id": "one", "name": "base.ipynb", "sha256": hashlib.sha256(raw).hexdigest()}
            with self.assertRaises(ApiError) as caught:
                store.access(room["id"], invitation, {"actor": "G", "session_type": "agent", "notebooks": [one]})
            self.assertEqual(str(caught.exception), HASH_MISMATCH_MESSAGE)
            result = store.access(room["id"], invitation, {"actor": "G", "session_type": "agent", "notebooks": [one, {**one, "client_id": "two"}]})
            self.assertEqual(len(result["mappings"]), 2)
        finally:
            temp.cleanup()

    def test_restricted_workspace_contains_no_private_manifest_fields(self):
        workspace = self.fx.store.workspace(self.fx.room["id"])
        dumped = json.dumps(workspace)
        for private in ("Alice", "Bob", "alice.ipynb", "base.ipynb", hashlib.sha256(self.fx.base).hexdigest(), "print('base')"):
            self.assertNotIn(private, dumped)
        self.assertEqual(len(workspace["submissions"]), 2)

    def test_note_concurrency_and_parent_cascade_are_audited(self):
        actor = self.fx.store.verify_session(self.fx.access()["token"], self.fx.room["id"])
        handle = self.fx.store.workspace(self.fx.room["id"])["submissions"][0]
        parent = str(uuid.uuid4())
        child = str(uuid.uuid4())
        parent_resource = self.fx.store.put_note(self.fx.room["id"], handle, parent, {
            "header": "Parent", "comment": "P", "anchors": [{"target": "cell", "cell_id": "student-code"}],
        }, actor, "*")
        self.fx.store.put_note(self.fx.room["id"], handle, child, {
            "header": "Child", "comment": "C",
            "anchors": [{"target": "note", "parent_runtime_note_id": parent}],
        }, actor, "*")
        updated = self.fx.store.put_note(self.fx.room["id"], handle, parent, {
            "header": "Parent", "comment": "updated", "anchors": [{"target": "cell", "cell_id": "student-code"}],
        }, actor, f'"{parent_resource["version"]}"')
        with self.assertRaises(ApiError) as caught:
            self.fx.store.put_note(self.fx.room["id"], handle, parent, updated["note"], actor, '"1"')
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(caught.exception.extra["current"]["version"], 2)
        deleted = self.fx.store.delete_note(self.fx.room["id"], handle, parent, actor, '"2"')
        self.assertIn(child, deleted["cascade_deleted"])
        actions = [event["action"] for event in self.fx.store.events(self.fx.room["id"])["events"]]
        self.assertIn("cascade_deleted", actions)

    def test_transactional_grade_mode_switch_and_stale_conflict(self):
        actor = self.fx.store.verify_session(self.fx.access()["token"], self.fx.room["id"])
        workspace = self.fx.store.workspace(self.fx.room["id"])
        handle, task = workspace["submissions"][0], workspace["tasks"][0]
        first = self.fx.store.put_task_grade(self.fx.room["id"], handle, task["id"], {"grade": 7, "comment": "ok"}, actor, "*")
        with self.assertRaises(ApiError):
            self.fx.store.put_task_grade(self.fx.room["id"], handle, task["id"], {"grade": 8}, actor, "*")
        whole = self.fx.store.put_notebook_grade(self.fx.room["id"], handle, {
            "grade": 6, "maximum": 10, "comment": "whole", "replace_task_grades": True,
        }, actor, "*")
        current = self.fx.store.workspace(self.fx.room["id"])
        self.assertEqual(current["task_grades"], [])
        self.assertEqual(current["notebook_grades"][0]["version"], whole["version"])
        with self.assertRaises(ApiError) as caught:
            self.fx.store.put_task_grade(self.fx.room["id"], handle, task["id"], {"grade": 8}, actor, "*")
        self.assertEqual(caught.exception.code, "grade_mode_conflict")
        self.assertEqual(first["version"], 1)

    def test_concurrent_note_additions_use_wal_transactions(self):
        token = self.fx.access()["token"]
        handle = self.fx.store.workspace(self.fx.room["id"])["submissions"][0]
        failures = []
        note_ids = [str(uuid.uuid4()) for _ in range(12)]

        def add(note_id):
            try:
                actor = self.fx.store.verify_session(token, self.fx.room["id"])
                self.fx.store.put_note(self.fx.room["id"], handle, note_id, {
                    "header": "Concurrent", "comment": note_id,
                    "anchors": [{"target": "cell", "cell_id": "student-code"}],
                }, actor, "*")
            except Exception as error:  # pragma: no cover - asserted below
                failures.append(error)

        threads = [threading.Thread(target=add, args=(note_id,)) for note_id in note_ids]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(failures, [])
        stored = {item["id"] for item in self.fx.store.workspace(self.fx.room["id"])["notes"]}
        self.assertTrue(set(note_ids).issubset(stored))

    def test_initial_grades_are_stored_and_audited(self):
        temp = tempfile.TemporaryDirectory()
        try:
            store = RoomStore(Path(temp.name) / "initial.sqlite3", "s" * 64)
            room = store.create_room("Initial grades")
            store.setup_room(room["id"], {
                "base": notebook_manifest("base.ipynb", self.fx.base),
                "students": [{
                    "student_name": "Alice", **notebook_manifest("alice.ipynb", self.fx.student_a),
                    "task_grades": [{"task_id": "task-cell-task-one", "grade": 8, "comment": "Imported"}],
                }],
                "tasks": [{"start_cell_id": "task-one", "end_cell_id": "base-code", "points": 10}],
            }, "Owner")
            store.finalize_room(room["id"], "Owner")
            workspace = store.workspace(room["id"])
            self.assertEqual(workspace["task_grades"][0]["grade"]["grade"], 8)
            self.assertIn("created", [event["action"] for event in store.events(room["id"])["events"]])
        finally:
            temp.cleanup()

    def test_credential_rotation_and_permanent_delete_have_audit_records(self):
        old_admin = self.fx.room["admin_token"]
        rotated = self.fx.store.rotate_admin_credential(self.fx.room["id"], "Owner")
        with self.assertRaises(ApiError):
            self.fx.store.check_admin(self.fx.room["id"], old_admin)
        self.fx.store.check_admin(self.fx.room["id"], rotated["admin_token"])
        room_id = self.fx.room["id"]
        self.fx.store.delete_room(room_id, "Deployment owner")
        events = self.fx.store.deployment_events()["events"]
        self.assertEqual(events[-1]["room_id"], room_id)
        self.assertEqual(events[-1]["action"], "room_permanently_deleted")

    def test_archive_and_invitation_rotation_revoke_sessions(self):
        access = self.fx.access()
        token = access["token"]
        self.fx.store.rotate_invitation(self.fx.room["id"], "Owner")
        with self.assertRaises(ApiError):
            self.fx.store.verify_session(token, self.fx.room["id"])
        self.fx.store.set_status(self.fx.room["id"], "archived", "Owner")
        actor = self.fx.store.verify_session(
            self.fx.store.issue_session(self.fx.room["id"], "Owner", "agent"), self.fx.room["id"]
        )
        handle = self.fx.store.workspace(self.fx.room["id"])["submissions"][0]
        with self.assertRaises(ApiError) as caught:
            self.fx.store.put_note(self.fx.room["id"], handle, str(uuid.uuid4()), {
                "comment": "no", "anchors": [{"target": "cell", "cell_id": "x"}],
            }, actor, "*")
        self.assertEqual(caught.exception.status, 423)

    def test_viewpoint_is_shared_and_audited(self):
        access = self.fx.access()
        actor = self.fx.store.verify_session(access["token"], self.fx.room["id"])
        handle = self.fx.store.workspace(self.fx.room["id"])["submissions"][0]
        before = self.fx.store.workspace(self.fx.room["id"])["room"]["sequence"]
        result = self.fx.store.set_viewpoint(self.fx.room["id"], {
            "submission_handle": handle,
            "position": {"logicalIndex": 4, "progress": 0.375},
        }, actor)
        self.assertEqual(result["viewpoint"]["submission_handle"], handle)
        self.assertEqual(result["viewpoint"]["logicalIndex"], 4)
        self.assertAlmostEqual(result["viewpoint"]["progress"], 0.375)
        workspace = self.fx.store.workspace(self.fx.room["id"])
        self.assertEqual(workspace["viewpoint"], result["viewpoint"])
        changes = self.fx.store.changes(self.fx.room["id"], before)
        self.assertEqual(changes["changes"][-1]["entity"], "viewpoint")
        with self.assertRaises(ApiError) as caught:
            self.fx.store.set_viewpoint(self.fx.room["id"], {
                "submission_handle": handle, "position": {"logicalIndex": -1},
            }, actor)
        self.assertEqual(caught.exception.status, 400)


class HttpApiTests(unittest.TestCase):
    def setUp(self):
        self.fx = RoomFixture(self)
        docs = Path(__file__).resolve().parents[1] / "docs"
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(
            self.fx.store, docs, deployment_admin_token="d" * 64, secure_cookies=True,
        ))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.fx.close()

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        payload = json.dumps(body).encode() if body is not None else None
        merged = dict(headers or {})
        if payload is not None:
            merged["Content-Type"] = "application/json"
        connection.request(method, path, body=payload, headers=merged)
        response = connection.getresponse()
        data = response.read()
        result = json.loads(data) if data else None
        response_headers = dict(response.getheaders())
        connection.close()
        return response.status, response_headers, result

    def access_body(self, kind):
        return {
            "actor": "API grader", "session_type": kind,
            "notebooks": [
                {"client_id": key, "name": name, "sha256": hashlib.sha256(raw).hexdigest()}
                for key, name, raw in (
                    ("base", "base.ipynb", self.fx.base),
                    ("a", "alice.ipynb", self.fx.student_a),
                    ("b", "bob.ipynb", self.fx.student_b),
                )
            ],
        }

    def test_public_create_and_admin_privacy_boundary(self):
        status, _, created = self.request("POST", "/api/v1/rooms", {"name": "HTTP room"})
        self.assertEqual(status, 201)
        self.assertIn("admin_token", created)
        status, _, private = self.request("GET", f'/api/v1/rooms/{self.fx.room["id"]}/admin/manifest', headers={
            "Authorization": f'Bearer {self.fx.room["admin_token"]}',
        })
        self.assertEqual(status, 200)
        self.assertEqual(private["notebooks"][1]["student_name"], "Alice")
        status, _, _ = self.request("GET", f'/api/v1/rooms/{self.fx.room["id"]}/admin/manifest')
        self.assertEqual(status, 401)

    def test_rooms_landing_redirects_to_trailing_slash(self):
        status, headers, result = self.request("GET", "/rooms?source=test")
        self.assertEqual(status, 308)
        self.assertEqual(headers["Location"], "/rooms/?source=test")
        self.assertIsNone(result)

    def test_invitation_query_is_redacted_from_request_log(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status, _, _ = self.request(
                "GET", "/api/v1/not-found?name=Grader&invitation=temporary-secret"
            )
        self.assertEqual(status, 404)
        self.assertNotIn("temporary-secret", output.getvalue())
        self.assertIn("invitation=[redacted]", output.getvalue())

    def test_browser_cookie_is_secure_and_token_is_not_in_json(self):
        status, headers, result = self.request("POST", f'/api/v1/rooms/{self.fx.room["id"]}/access', self.access_body("browser"), {
            "Authorization": f'Bearer {self.fx.finalized["invitation"]}',
        })
        self.assertEqual(status, 200)
        self.assertNotIn("token", result)
        cookie = headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("Secure", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertIn(f'Path=/api/v1/rooms/{self.fx.room["id"]}', cookie)
        status, _, workspace = self.request("GET", f'/api/v1/rooms/{self.fx.room["id"]}/workspace', headers={"Cookie": cookie.split(";", 1)[0]})
        self.assertEqual(status, 200)
        self.assertNotIn("Alice", json.dumps(workspace))

    def test_browser_cookies_for_two_rooms_do_not_overwrite_each_other(self):
        second = self.fx.store.create_room("Second room")
        self.fx.store.setup_room(second["id"], {
            "base": notebook_manifest("base.ipynb", self.fx.base),
            "students": [
                {"student_name": "Alice", **notebook_manifest("alice.ipynb", self.fx.student_a)},
                {"student_name": "Bob", **notebook_manifest("bob.ipynb", self.fx.student_b)},
            ],
            "tasks": [{"start_cell_id": "task-one", "end_cell_id": "base-code", "points": 10}],
        }, "Owner")
        second_invitation = self.fx.store.finalize_room(second["id"], "Owner")["invitation"]

        cookies = []
        for room_id, invitation in (
            (self.fx.room["id"], self.fx.finalized["invitation"]),
            (second["id"], second_invitation),
        ):
            status, headers, _ = self.request(
                "POST", f"/api/v1/rooms/{room_id}/access", self.access_body("browser"),
                {"Authorization": f"Bearer {invitation}"},
            )
            self.assertEqual(status, 200)
            cookies.append(headers["Set-Cookie"].split(";", 1)[0])

        self.assertNotEqual(cookies[0].split("=", 1)[0], cookies[1].split("=", 1)[0])
        cookie_header = "; ".join(cookies)
        for room_id in (self.fx.room["id"], second["id"]):
            status, _, _ = self.request(
                "GET", f"/api/v1/rooms/{room_id}/workspace", headers={"Cookie": cookie_header},
            )
            self.assertEqual(status, 200)

    def test_agent_token_and_generic_hash_mismatch(self):
        status, _, result = self.request("POST", f'/api/v1/rooms/{self.fx.room["id"]}/access', self.access_body("agent"), {
            "Authorization": f'Bearer {self.fx.finalized["invitation"]}',
        })
        self.assertEqual(status, 200)
        self.assertIn("token", result)
        wrong = self.access_body("agent")
        wrong["notebooks"].pop()
        status, _, result = self.request("POST", f'/api/v1/rooms/{self.fx.room["id"]}/access', wrong, {
            "Authorization": f'Bearer {self.fx.finalized["invitation"]}',
        })
        self.assertEqual(status, 403)
        self.assertEqual(result, {"error": "hash_mismatch", "message": HASH_MISMATCH_MESSAGE})

    def test_only_agent_sessions_can_update_shared_viewpoint(self):
        status, _, agent = self.request("POST", f'/api/v1/rooms/{self.fx.room["id"]}/access', self.access_body("agent"), {
            "Authorization": f'Bearer {self.fx.finalized["invitation"]}',
        })
        self.assertEqual(status, 200)
        handle = self.fx.store.workspace(self.fx.room["id"])["submissions"][0]
        status, _, result = self.request("POST", f'/api/v1/rooms/{self.fx.room["id"]}/viewpoint', {
            "submission_handle": handle,
            "position": {"logicalIndex": 1, "progress": 0.5},
        }, {"Authorization": f'Bearer {agent["token"]}'})
        self.assertEqual(status, 200)
        self.assertEqual(result["viewpoint"]["submission_handle"], handle)
        self.assertEqual(self.fx.store.workspace(self.fx.room["id"])["viewpoint"]["logicalIndex"], 1)
        cli_result = request_viewpoint({
            "base_url": f"http://127.0.0.1:{self.server.server_port}",
            "room_id": self.fx.room["id"],
            "token": agent["token"],
        }, handle, {"logicalIndex": 3, "progress": 0.25}, 5)
        self.assertEqual(cli_result["viewpoint"]["logicalIndex"], 3)
        self.assertAlmostEqual(cli_result["viewpoint"]["progress"], 0.25)

        status, headers, _ = self.request("POST", f'/api/v1/rooms/{self.fx.room["id"]}/access', self.access_body("browser"), {
            "Authorization": f'Bearer {self.fx.finalized["invitation"]}',
        })
        self.assertEqual(status, 200)
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        status, _, result = self.request("POST", f'/api/v1/rooms/{self.fx.room["id"]}/viewpoint', {
            "submission_handle": handle, "position": {"logicalIndex": 2},
        }, {"Cookie": cookie})
        self.assertEqual(status, 403)
        self.assertEqual(result["error"], "agent_required")


if __name__ == "__main__":
    unittest.main()
