#!/usr/bin/env python3
"""Serve persistent, privacy-scoped rooms for the multi-notebook grader."""

from __future__ import annotations

import argparse
import base64
import collections
import hashlib
import hmac
import json
import math
import mimetypes
import os
import re
import secrets
import sqlite3
import threading
import time
import uuid
from contextlib import closing, contextmanager
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import unquote, urlparse


MAX_REQUEST_BYTES = 8 * 1024 * 1024
SESSION_COOKIE_PREFIX = "multi_notebook_room_session_"
HASH_MISMATCH_MESSAGE = "The current set of hashes is incorrect."
ROOM_NAME_RE = re.compile(r"\s+")
HEX_SHA256_RE = re.compile(r"[0-9a-f]{64}")
TOKEN_TTL_SECONDS = 12 * 60 * 60
AGENT_TOKEN_TTL_SECONDS = 60 * 60


class ApiError(ValueError):
    def __init__(self, status: int, message: str, *, code: str = "invalid_request", extra: dict[str, Any] | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.extra = extra or {}


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def session_cookie_name(room_id: str) -> str:
    """Keep browser sessions independent for every room."""
    return SESSION_COOKIE_PREFIX + room_id.replace("-", "")


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_token() -> str:
    return secrets.token_urlsafe(32)


def new_identifier() -> str:
    return str(uuid.uuid4())


def required_text(value: Any, label: str, *, maximum: int = 500) -> str:
    if not isinstance(value, str):
        raise ApiError(HTTPStatus.BAD_REQUEST, f"{label} must be a string")
    cleaned = ROOM_NAME_RE.sub(" ", value).strip()
    if not cleaned:
        raise ApiError(HTTPStatus.BAD_REQUEST, f"{label} must not be empty")
    if len(cleaned) > maximum:
        raise ApiError(HTTPStatus.BAD_REQUEST, f"{label} is too long")
    return cleaned


def required_uuid(value: Any, label: str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError) as error:
        raise ApiError(HTTPStatus.BAD_REQUEST, f"{label} must be a UUID") from error


def b64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def fnv1a(value: str) -> str:
    result = 0x811C9DC5
    encoded = value.encode("utf-16-le", "surrogatepass")
    for offset in range(0, len(encoded), 2):
        code_unit = encoded[offset] | (encoded[offset + 1] << 8)
        result ^= code_unit
        result = (result * 0x01000193) & 0xFFFFFFFF
    return f"{result:08x}"


def source_text(cell: dict[str, Any]) -> str:
    source = cell.get("source", "")
    if isinstance(source, list):
        if not all(isinstance(item, str) for item in source):
            raise ApiError(HTTPStatus.BAD_REQUEST, "Notebook cell source arrays must contain strings")
        return "".join(source)
    if not isinstance(source, str):
        raise ApiError(HTTPStatus.BAD_REQUEST, "Notebook cell source must be a string or string array")
    return source


def normalized_cells(notebook: Any, label: str) -> list[dict[str, Any]]:
    if not isinstance(notebook, dict) or not isinstance(notebook.get("cells"), list):
        raise ApiError(HTTPStatus.BAD_REQUEST, f"{label} is not a notebook")
    result: list[dict[str, Any]] = []
    reserved = {
        str(cell.get("id", "")).strip()
        for cell in notebook["cells"]
        if isinstance(cell, dict) and str(cell.get("id", "")).strip()
    }
    seen: set[str] = set()
    for index, cell in enumerate(notebook["cells"]):
        if not isinstance(cell, dict):
            raise ApiError(HTTPStatus.BAD_REQUEST, f"{label} cell {index + 1} must be an object")
        cell_type = str(cell.get("cell_type", ""))
        source = source_text(cell)
        cell_id = str(cell.get("id", "")).strip()
        if not cell_id or cell_id in seen:
            salt = 0
            while True:
                candidate = fnv1a(f"{cell_type}\0{source}\0{index}\0{salt}")
                salt += 1
                if candidate not in seen and candidate not in reserved:
                    cell_id = candidate
                    break
        seen.add(cell_id)
        result.append({"index": index, "id": cell_id, "cell_type": cell_type, "source": source})
    return result


def parse_notebook_manifest(
    item: Any, label: str, *, allowed_extra: set[str] | None = None
) -> tuple[str, list[dict[str, Any]]]:
    if not isinstance(item, dict):
        raise ApiError(HTTPStatus.BAD_REQUEST, f"{label} must be an object")
    if "content_base64" in item:
        raise ApiError(HTTPStatus.BAD_REQUEST, f"{label}.content_base64 is forbidden; send sha256 and source cells only")
    unsupported_item = set(item) - {"notebook_name", "sha256", "cells"} - (allowed_extra or set())
    if unsupported_item:
        raise ApiError(
            HTTPStatus.BAD_REQUEST,
            f"{label} contains unsupported notebook data: {', '.join(sorted(unsupported_item))}",
        )
    digest = item.get("sha256")
    if not isinstance(digest, str) or not HEX_SHA256_RE.fullmatch(digest):
        raise ApiError(HTTPStatus.BAD_REQUEST, f"{label}.sha256 must be a lowercase SHA-256 digest")
    cells = item.get("cells")
    if not isinstance(cells, list):
        raise ApiError(HTTPStatus.BAD_REQUEST, f"{label}.cells must be an array")
    for index, cell in enumerate(cells):
        if not isinstance(cell, dict):
            raise ApiError(HTTPStatus.BAD_REQUEST, f"{label}.cells[{index}] must be an object")
        unsupported = set(cell) - {"id", "cell_type", "source"}
        if unsupported:
            raise ApiError(
                HTTPStatus.BAD_REQUEST,
                f"{label}.cells[{index}] contains unsupported notebook data: {', '.join(sorted(unsupported))}",
            )
    return digest, normalized_cells({"cells": cells}, label)


def task_title(cell: dict[str, Any], index: int) -> tuple[str, str]:
    first = str(cell.get("source", "")).splitlines()[0] if cell.get("source") else ""
    match = re.match(r"^\s*(?:#{1,6}\s*)?(\d+(?:\.\d+)*)(?:\s*[.)])?\s+(.+?)\s*$", first)
    if match:
        number = match.group(1)
        return number, f"{number} {re.sub(r'[_*`]+', '', match.group(2)).strip()}"
    cleaned = re.sub(r"^\s*#{1,6}\s*", "", first)
    cleaned = re.sub(r"[_*`]+", "", cleaned).strip()
    return str(index + 1), cleaned or f"Task {index + 1}"


class RoomStore:
    def __init__(self, database_path: str | os.PathLike[str], session_secret: str):
        self.database_path = Path(database_path).expanduser().resolve()
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self.session_secret = session_secret.encode("utf-8")
        self._schema_lock = threading.Lock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 30000")
        return connection

    def _initialize(self) -> None:
        with self._schema_lock, closing(self._connect()) as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS rooms (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('draft','active','archived')),
                    admin_digest TEXT NOT NULL,
                    invitation_digest TEXT,
                    session_generation INTEGER NOT NULL DEFAULT 0,
                    sequence INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    finalized_at TEXT
                );
                CREATE TABLE IF NOT EXISTS notebooks (
                    id TEXT PRIMARY KEY,
                    room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
                    role TEXT NOT NULL CHECK(role IN ('base','student')),
                    submission_handle TEXT,
                    student_name TEXT,
                    notebook_name TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    position INTEGER NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS notebook_room_position ON notebooks(room_id, position);
                CREATE UNIQUE INDEX IF NOT EXISTS notebook_room_handle ON notebooks(room_id, submission_handle) WHERE submission_handle IS NOT NULL;
                CREATE TABLE IF NOT EXISTS notebook_cells (
                    notebook_id TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
                    cell_index INTEGER NOT NULL,
                    cell_id TEXT NOT NULL,
                    cell_type TEXT NOT NULL,
                    source TEXT NOT NULL,
                    PRIMARY KEY(notebook_id, cell_index)
                );
                CREATE TABLE IF NOT EXISTS tasks (
                    room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
                    id TEXT NOT NULL,
                    position INTEGER NOT NULL,
                    number TEXT NOT NULL,
                    title TEXT NOT NULL,
                    points REAL NOT NULL,
                    start_cell_id TEXT NOT NULL,
                    end_cell_id TEXT NOT NULL,
                    PRIMARY KEY(room_id, id)
                );
                CREATE TABLE IF NOT EXISTS notes (
                    room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
                    submission_handle TEXT NOT NULL,
                    id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    payload TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(room_id, submission_handle, id)
                );
                CREATE TABLE IF NOT EXISTS task_grades (
                    room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
                    submission_handle TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    payload TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(room_id, submission_handle, task_id)
                );
                CREATE TABLE IF NOT EXISTS notebook_grades (
                    room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
                    submission_handle TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    payload TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(room_id, submission_handle)
                );
                CREATE TABLE IF NOT EXISTS viewpoints (
                    room_id TEXT PRIMARY KEY REFERENCES rooms(id) ON DELETE CASCADE,
                    submission_handle TEXT NOT NULL,
                    logical_index INTEGER NOT NULL,
                    progress REAL NOT NULL,
                    cell_id TEXT,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
                    sequence INTEGER NOT NULL,
                    actor TEXT NOT NULL,
                    actor_kind TEXT NOT NULL,
                    entity TEXT NOT NULL,
                    action TEXT NOT NULL,
                    submission_handle TEXT,
                    resource_id TEXT,
                    before_json TEXT,
                    after_json TEXT,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(room_id, sequence)
                );
                CREATE TABLE IF NOT EXISTS deployment_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    room_id TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    action TEXT NOT NULL,
                    before_json TEXT,
                    created_at TEXT NOT NULL
                );
                """
            )

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        db = self._connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise
        finally:
            db.close()

    def _room(self, db: sqlite3.Connection, room_id: str) -> sqlite3.Row:
        row = db.execute("SELECT * FROM rooms WHERE id = ?", (room_id,)).fetchone()
        if row is None:
            raise ApiError(HTTPStatus.NOT_FOUND, "Room not found", code="room_not_found")
        return row

    def create_room(self, name: Any) -> dict[str, Any]:
        room_id = new_identifier()
        admin_token = new_token()
        created_at = now_iso()
        with self.transaction() as db:
            db.execute(
                "INSERT INTO rooms(id,name,status,admin_digest,created_at) VALUES(?,?,?,?,?)",
                (room_id, required_text(name, "name", maximum=200), "draft", token_digest(admin_token), created_at),
            )
        return {"id": room_id, "name": required_text(name, "name", maximum=200), "status": "draft", "admin_token": admin_token}

    def check_admin(self, room_id: str, supplied: str, deployment_token: str | None = None) -> sqlite3.Row:
        with closing(self._connect()) as db:
            room = self._room(db, room_id)
            valid = hmac.compare_digest(token_digest(supplied), room["admin_digest"])
            if deployment_token:
                valid = valid or hmac.compare_digest(supplied, deployment_token)
            if not valid:
                raise ApiError(HTTPStatus.UNAUTHORIZED, "Administrator access is required", code="admin_required")
            return room

    def setup_room(self, room_id: str, value: Any, actor: str) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise ApiError(HTTPStatus.BAD_REQUEST, "Manifest must be an object")
        base_digest, base_cells = parse_notebook_manifest(value.get("base"), "base")
        base_name = required_text(value.get("base", {}).get("notebook_name"), "base.notebook_name")
        raw_students = value.get("students")
        if not isinstance(raw_students, list) or not raw_students:
            raise ApiError(HTTPStatus.BAD_REQUEST, "students must be a non-empty array")
        parsed_students = []
        for index, item in enumerate(raw_students):
            digest, cells = parse_notebook_manifest(
                item,
                f"students[{index}]",
                allowed_extra={"student_name", "notes", "task_grades", "notebook_grade"},
            )
            parsed_students.append({
                "student_name": required_text(item.get("student_name"), f"students[{index}].student_name"),
                "notebook_name": required_text(item.get("notebook_name"), f"students[{index}].notebook_name"),
                "sha256": digest,
                "cells": cells,
                "notes": item.get("notes", []),
                "task_grades": item.get("task_grades", []),
                "notebook_grade": item.get("notebook_grade"),
            })
        tasks = self._validate_tasks(value.get("tasks"), base_cells)
        with self.transaction() as db:
            room = self._room(db, room_id)
            if room["status"] != "draft":
                raise ApiError(HTTPStatus.CONFLICT, "A finalized room manifest is immutable", code="room_finalized")
            db.execute("DELETE FROM notes WHERE room_id = ?", (room_id,))
            db.execute("DELETE FROM task_grades WHERE room_id = ?", (room_id,))
            db.execute("DELETE FROM notebook_grades WHERE room_id = ?", (room_id,))
            db.execute("DELETE FROM viewpoints WHERE room_id = ?", (room_id,))
            db.execute("DELETE FROM notebooks WHERE room_id = ?", (room_id,))
            db.execute("DELETE FROM tasks WHERE room_id = ?", (room_id,))
            base_id = new_identifier()
            db.execute(
                "INSERT INTO notebooks(id,room_id,role,notebook_name,sha256,position) VALUES(?,?,?,?,?,?)",
                (base_id, room_id, "base", base_name, base_digest, 0),
            )
            self._insert_cells(db, base_id, base_cells)
            handles = []
            for index, item in enumerate(parsed_students):
                notebook_id = new_identifier()
                handle = new_token()
                handles.append(handle)
                db.execute(
                    "INSERT INTO notebooks(id,room_id,role,submission_handle,student_name,notebook_name,sha256,position) VALUES(?,?,?,?,?,?,?,?)",
                    (
                        notebook_id, room_id, "student", handle, item["student_name"], item["notebook_name"],
                        item["sha256"], index + 1,
                    ),
                )
                self._insert_cells(db, notebook_id, item["cells"])
                inserted_notes = self._insert_initial_notes(db, room_id, handle, item["notes"])
                for note_id in inserted_notes:
                    saved = db.execute(
                        "SELECT * FROM notes WHERE room_id=? AND submission_handle=? AND id=?",
                        (room_id, handle, note_id),
                    ).fetchone()
                    self._event(
                        db, room_id, actor, "admin", "note", "created", handle, note_id,
                        None, self._note_resource(saved),
                    )
            for task in tasks:
                db.execute(
                    "INSERT INTO tasks(room_id,id,position,number,title,points,start_cell_id,end_cell_id) VALUES(?,?,?,?,?,?,?,?)",
                    (room_id, task["id"], task["position"], task["number"], task["title"], task["points"], task["start_cell_id"], task["end_cell_id"]),
                )
            for handle, item in zip(handles, parsed_students):
                self._insert_initial_grades(db, room_id, handle, item, tasks, actor)
            self._event(db, room_id, actor, "admin", "manifest", "configured", None, None, None, {
                "base_notebook_name": base_name,
                "student_count": len(parsed_students),
                "task_count": len(tasks),
            })
        return {"configured": True, "student_count": len(parsed_students), "task_count": len(tasks)}

    @staticmethod
    def _insert_cells(db: sqlite3.Connection, notebook_id: str, cells: list[dict[str, Any]]) -> None:
        db.executemany(
            "INSERT INTO notebook_cells(notebook_id,cell_index,cell_id,cell_type,source) VALUES(?,?,?,?,?)",
            [
                (notebook_id, cell["index"], cell["id"], cell["cell_type"], cell["source"])
                for cell in cells if cell["cell_type"] in {"code", "markdown"}
            ],
        )

    @staticmethod
    def _insert_initial_notes(db: sqlite3.Connection, room_id: str, handle: str, notes: Any) -> list[str]:
        if not isinstance(notes, list):
            raise ApiError(HTTPStatus.BAD_REQUEST, "Initial notes must be an array")
        created = now_iso()
        note_ids: dict[str, str] = {}
        inserted: list[str] = []
        for index, raw_note in enumerate(notes):
            if not isinstance(raw_note, dict):
                raise ApiError(HTTPStatus.BAD_REQUEST, "Initial notes must contain objects")
            supplied = raw_note.get("runtime_note_id")
            try:
                note_id = required_uuid(supplied, "runtime_note_id") if supplied else new_identifier()
            except ApiError:
                note_id = new_identifier()
            note_ids[str(raw_note.get("note_id", index))] = note_id
            note_ids[str(index)] = note_id
        for index, raw_note in enumerate(notes):
            note_id = note_ids[str(raw_note.get("note_id", index))]
            payload = dict(raw_note)
            payload.pop("note_id", None)
            payload["runtime_note_id"] = note_id
            anchors = payload.get("anchors")
            if isinstance(anchors, list):
                converted = []
                for anchor in anchors:
                    clean_anchor = dict(anchor) if isinstance(anchor, dict) else anchor
                    if isinstance(clean_anchor, dict) and clean_anchor.get("target") == "note":
                        legacy_parent = clean_anchor.pop("parent_note_id", None)
                        if legacy_parent is not None and not clean_anchor.get("parent_runtime_note_id"):
                            clean_anchor["parent_runtime_note_id"] = note_ids.get(str(legacy_parent))
                    converted.append(clean_anchor)
                payload["anchors"] = converted
            RoomStore._validate_note_payload(payload)
            db.execute(
                "INSERT INTO notes(room_id,submission_handle,id,version,payload,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                (room_id, handle, note_id, 1, compact_json(payload), created, created),
            )
            inserted.append(note_id)
        return inserted

    def _insert_initial_grades(
        self, db: sqlite3.Connection, room_id: str, handle: str, item: dict[str, Any],
        tasks: list[dict[str, Any]], actor: str,
    ) -> None:
        raw_task_grades = item["task_grades"]
        if not isinstance(raw_task_grades, list):
            raise ApiError(HTTPStatus.BAD_REQUEST, "Initial task grades must be an array")
        tasks_by_id = {task["id"]: task for task in tasks}
        cleaned_tasks: list[tuple[str, dict[str, Any]]] = []
        for index, raw_grade in enumerate(raw_task_grades):
            if not isinstance(raw_grade, dict):
                raise ApiError(HTTPStatus.BAD_REQUEST, f"Initial task grade {index + 1} must be an object")
            task_id = required_text(raw_grade.get("task_id", raw_grade.get("taskId")), "task_id")
            task = tasks_by_id.get(task_id)
            if task is None:
                raise ApiError(HTTPStatus.BAD_REQUEST, "Initial grade references an unknown task")
            clean = self._clean_grade(raw_grade.get("grade") if isinstance(raw_grade.get("grade"), dict) else raw_grade,
                                      maximum=task["points"], task=True)
            cleaned_tasks.append((task_id, clean))
        raw_whole = item["notebook_grade"]
        clean_whole = None
        if raw_whole is not None:
            maximum = sum(task["points"] for task in tasks)
            clean_whole = self._clean_grade(
                raw_whole.get("grade") if isinstance(raw_whole, dict) and isinstance(raw_whole.get("grade"), dict) else raw_whole,
                maximum=maximum, task=False,
            )
            cleaned_tasks = [entry for entry in cleaned_tasks if entry[1].get("source") == "automatic-no-diff"]
        timestamp = now_iso()
        for task_id, clean in cleaned_tasks:
            db.execute(
                "INSERT INTO task_grades(room_id,submission_handle,task_id,version,payload,updated_at) VALUES(?,?,?,?,?,?)",
                (room_id, handle, task_id, 1, compact_json(clean), timestamp),
            )
            row = db.execute(
                "SELECT * FROM task_grades WHERE room_id=? AND submission_handle=? AND task_id=?",
                (room_id, handle, task_id),
            ).fetchone()
            self._event(db, room_id, actor, "admin", "task_grade", "created", handle, task_id, None, self._grade_resource(row, "task"))
        if clean_whole is not None:
            db.execute(
                "INSERT INTO notebook_grades(room_id,submission_handle,version,payload,updated_at) VALUES(?,?,?,?,?)",
                (room_id, handle, 1, compact_json(clean_whole), timestamp),
            )
            row = db.execute(
                "SELECT * FROM notebook_grades WHERE room_id=? AND submission_handle=?", (room_id, handle)
            ).fetchone()
            self._event(db, room_id, actor, "admin", "notebook_grade", "created", handle, "notebook", None, self._grade_resource(row, "notebook"))

    @staticmethod
    def _validate_tasks(value: Any, base_cells: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not isinstance(value, list) or not value:
            raise ApiError(HTTPStatus.BAD_REQUEST, "tasks must be a non-empty array")
        by_id = {cell["id"]: cell for cell in base_cells}
        indexes = {cell["id"]: cell["index"] for cell in base_cells}
        result = []
        previous_end = -1
        for index, item in enumerate(value):
            if not isinstance(item, dict):
                raise ApiError(HTTPStatus.BAD_REQUEST, f"tasks[{index}] must be an object")
            start = required_text(item.get("start_cell_id"), f"tasks[{index}].start_cell_id")
            end = required_text(item.get("end_cell_id", start), f"tasks[{index}].end_cell_id")
            if start not in indexes or end not in indexes:
                raise ApiError(HTTPStatus.BAD_REQUEST, f"tasks[{index}] references a missing base cell")
            if indexes[start] <= previous_end or indexes[end] < indexes[start]:
                raise ApiError(HTTPStatus.BAD_REQUEST, "Task ranges must be ordered and non-overlapping")
            previous_end = indexes[end]
            points = item.get("points")
            try:
                numeric_points = float(points)
            except (TypeError, ValueError, OverflowError):
                numeric_points = math.nan
            if (
                isinstance(points, bool)
                or not isinstance(points, (int, float))
                or not math.isfinite(numeric_points)
                or numeric_points < 0
            ):
                raise ApiError(HTTPStatus.BAD_REQUEST, f"tasks[{index}].points must be a finite non-negative number")
            number, title = task_title(by_id[start], index)
            result.append({
                "id": f"task-cell-{start}", "position": index, "number": number, "title": title,
                "points": numeric_points, "start_cell_id": start, "end_cell_id": end,
            })
        return result

    def finalize_room(self, room_id: str, actor: str) -> dict[str, Any]:
        invitation = new_token()
        with self.transaction() as db:
            room = self._room(db, room_id)
            if room["status"] != "draft":
                raise ApiError(HTTPStatus.CONFLICT, "Room is already finalized", code="room_finalized")
            count = db.execute("SELECT COUNT(*) FROM notebooks WHERE room_id = ?", (room_id,)).fetchone()[0]
            if count < 2:
                raise ApiError(HTTPStatus.CONFLICT, "Configure the room before finalizing it", code="manifest_missing")
            db.execute(
                "UPDATE rooms SET status='active', invitation_digest=?, finalized_at=? WHERE id=?",
                (token_digest(invitation), now_iso(), room_id),
            )
            self._event(db, room_id, actor, "admin", "room", "finalized", None, room_id, None, {"status": "active"})
        return {"id": room_id, "status": "active", "invitation": invitation}

    def access(self, room_id: str, invitation: str, value: Any) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise ApiError(HTTPStatus.BAD_REQUEST, "Access request must be an object")
        actor = required_text(value.get("actor"), "actor", maximum=200)
        session_type = value.get("session_type")
        if session_type not in {"browser", "agent"}:
            raise ApiError(HTTPStatus.BAD_REQUEST, "session_type must be browser or agent")
        supplied = value.get("notebooks")
        if not isinstance(supplied, list):
            raise ApiError(HTTPStatus.BAD_REQUEST, "notebooks must be an array")
        clean = []
        for index, item in enumerate(supplied):
            if not isinstance(item, dict):
                raise ApiError(HTTPStatus.BAD_REQUEST, f"notebooks[{index}] must be an object")
            client_id = required_text(item.get("client_id"), f"notebooks[{index}].client_id", maximum=200)
            digest = str(item.get("sha256", "")).lower()
            if not HEX_SHA256_RE.fullmatch(digest):
                raise ApiError(HTTPStatus.FORBIDDEN, HASH_MISMATCH_MESSAGE, code="hash_mismatch")
            name = str(item.get("name", ""))
            clean.append({"client_id": client_id, "sha256": digest, "name": name})
        with closing(self._connect()) as db:
            room = self._room(db, room_id)
            if room["status"] != "active":
                raise ApiError(HTTPStatus.LOCKED, "Room is not active", code="room_inactive")
            expected_invitation = room["invitation_digest"] or ""
            if not hmac.compare_digest(token_digest(invitation), expected_invitation):
                raise ApiError(HTTPStatus.UNAUTHORIZED, "A valid room invitation is required", code="invitation_required")
            expected = [dict(row) for row in db.execute(
                "SELECT role,submission_handle,notebook_name,sha256,position FROM notebooks WHERE room_id=? ORDER BY position",
                (room_id,),
            )]
            if collections.Counter(item["sha256"] for item in clean) != collections.Counter(item["sha256"] for item in expected):
                raise ApiError(HTTPStatus.FORBIDDEN, HASH_MISMATCH_MESSAGE, code="hash_mismatch")
            remaining = list(expected)
            mappings = []
            for supplied_item in clean:
                matches = [item for item in remaining if item["sha256"] == supplied_item["sha256"]]
                exact = [item for item in matches if item["notebook_name"] == supplied_item["name"]]
                selected = (exact or matches)[0]
                remaining.remove(selected)
                mapping = {"client_id": supplied_item["client_id"], "role": selected["role"]}
                if selected["role"] == "student":
                    mapping["submission_handle"] = selected["submission_handle"]
                mappings.append(mapping)
            tasks = [self._public_task(row) for row in db.execute(
                "SELECT * FROM tasks WHERE room_id=? ORDER BY position", (room_id,)
            )]
        session = self.issue_session(room_id, actor, session_type)
        return {"room_id": room_id, "actor": actor, "session_type": session_type, "token": session, "mappings": mappings, "tasks": tasks}

    def issue_session(self, room_id: str, actor: str, session_type: str) -> str:
        with closing(self._connect()) as db:
            room = self._room(db, room_id)
            generation = room["session_generation"]
        ttl = AGENT_TOKEN_TTL_SECONDS if session_type == "agent" else TOKEN_TTL_SECONDS
        body = compact_json({
            "room": room_id, "actor": actor, "kind": session_type,
            "generation": generation, "exp": int(time.time()) + ttl,
        })
        encoded = b64url_encode(body.encode("utf-8"))
        signature = b64url_encode(hmac.new(self.session_secret, encoded.encode("ascii"), hashlib.sha256).digest())
        return f"{encoded}.{signature}"

    def verify_session(self, token: str, room_id: str) -> dict[str, Any]:
        try:
            encoded, supplied_signature = token.split(".", 1)
            expected = b64url_encode(hmac.new(self.session_secret, encoded.encode("ascii"), hashlib.sha256).digest())
            if not hmac.compare_digest(supplied_signature, expected):
                raise ValueError
            payload = json.loads(b64url_decode(encoded).decode("utf-8"))
            if payload.get("room") != room_id or int(payload.get("exp", 0)) < int(time.time()):
                raise ValueError
            payload["actor"] = required_text(payload.get("actor"), "actor", maximum=200)
            if payload.get("kind") not in {"browser", "agent"}:
                raise ValueError
            with closing(self._connect()) as db:
                room = self._room(db, room_id)
                if int(payload.get("generation", -1)) != int(room["session_generation"]):
                    raise ValueError
            return payload
        except (ValueError, TypeError, KeyError, json.JSONDecodeError, UnicodeDecodeError) as error:
            raise ApiError(HTTPStatus.UNAUTHORIZED, "A valid room session is required", code="session_required") from error

    def workspace(self, room_id: str) -> dict[str, Any]:
        with closing(self._connect()) as db:
            room = self._room(db, room_id)
            tasks = [self._public_task(row) for row in db.execute("SELECT * FROM tasks WHERE room_id=? ORDER BY position", (room_id,))]
            handles = [row[0] for row in db.execute(
                "SELECT submission_handle FROM notebooks WHERE room_id=? AND role='student' ORDER BY position", (room_id,)
            )]
            notes = [self._note_resource(row) for row in db.execute(
                "SELECT * FROM notes WHERE room_id=? ORDER BY submission_handle,created_at,id", (room_id,)
            )]
            task_grades = [self._grade_resource(row, "task") for row in db.execute(
                "SELECT * FROM task_grades WHERE room_id=? ORDER BY submission_handle,task_id", (room_id,)
            )]
            notebook_grades = [self._grade_resource(row, "notebook") for row in db.execute(
                "SELECT * FROM notebook_grades WHERE room_id=? ORDER BY submission_handle", (room_id,)
            )]
            viewpoint_row = db.execute(
                "SELECT * FROM viewpoints WHERE room_id=?", (room_id,)
            ).fetchone()
            return {
                "room": {"id": room_id, "status": room["status"], "sequence": room["sequence"]},
                "tasks": tasks, "submissions": handles, "notes": notes,
                "task_grades": task_grades, "notebook_grades": notebook_grades,
                "viewpoint": self._viewpoint_resource(viewpoint_row) if viewpoint_row else None,
            }

    @staticmethod
    def _public_task(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"], "position": row["position"], "number": row["number"], "title": row["title"],
            "points": row["points"], "start_cell_id": row["start_cell_id"], "end_cell_id": row["end_cell_id"],
        }

    @staticmethod
    def _note_resource(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "submission_handle": row["submission_handle"], "id": row["id"], "version": row["version"],
            "note": json.loads(row["payload"]), "updated_at": row["updated_at"],
        }

    @staticmethod
    def _grade_resource(row: sqlite3.Row, kind: str) -> dict[str, Any]:
        result = {
            "submission_handle": row["submission_handle"], "version": row["version"],
            "grade": json.loads(row["payload"]), "updated_at": row["updated_at"],
        }
        if kind == "task":
            result["task_id"] = row["task_id"]
        return result

    @staticmethod
    def _viewpoint_resource(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "submission_handle": row["submission_handle"],
            "logicalIndex": int(row["logical_index"]),
            "progress": float(row["progress"]),
            "cellId": row["cell_id"],
            "updated_at": row["updated_at"],
        }

    @staticmethod
    def _viewpoint_position(value: Any) -> tuple[int, float, str | None]:
        if not isinstance(value, dict):
            raise ApiError(HTTPStatus.BAD_REQUEST, "position must be an object")
        logical = value.get("logicalIndex", value.get("logical_index"))
        if isinstance(logical, bool) or not isinstance(logical, int) or logical < 0:
            raise ApiError(HTTPStatus.BAD_REQUEST, "position.logicalIndex must be a non-negative integer")
        progress = value.get("progress", 0)
        if isinstance(progress, bool) or not isinstance(progress, (int, float)) or not 0 <= float(progress) <= 1:
            raise ApiError(HTTPStatus.BAD_REQUEST, "position.progress must be a number from 0 to 1")
        cell_id = value.get("cellId", value.get("cell_id"))
        if cell_id is not None:
            cell_id = required_text(cell_id, "position.cellId", maximum=200)
        return logical, float(progress), cell_id

    def set_viewpoint(self, room_id: str, value: Any, actor: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise ApiError(HTTPStatus.BAD_REQUEST, "Viewpoint must be an object")
        handle = required_text(value.get("submission_handle"), "submission_handle", maximum=500)
        position = value.get("position", value)
        logical_index, progress, cell_id = self._viewpoint_position(position)
        with self.transaction() as db:
            self._ensure_mutable_submission(db, room_id, handle)
            row = db.execute("SELECT * FROM viewpoints WHERE room_id=?", (room_id,)).fetchone()
            before = self._viewpoint_resource(row) if row else None
            updated_at = now_iso()
            db.execute(
                "INSERT INTO viewpoints(room_id,submission_handle,logical_index,progress,cell_id,updated_at) "
                "VALUES(?,?,?,?,?,?) ON CONFLICT(room_id) DO UPDATE SET "
                "submission_handle=excluded.submission_handle,logical_index=excluded.logical_index,"
                "progress=excluded.progress,cell_id=excluded.cell_id,updated_at=excluded.updated_at",
                (room_id, handle, logical_index, progress, cell_id, updated_at),
            )
            saved = db.execute("SELECT * FROM viewpoints WHERE room_id=?", (room_id,)).fetchone()
            after = self._viewpoint_resource(saved)
            sequence = self._event(
                db, room_id, actor["actor"], actor["kind"], "viewpoint", "updated", handle,
                "viewpoint", before, after,
            )
        return {"viewpoint": after, "sequence": sequence}

    def changes(self, room_id: str, after: int) -> dict[str, Any]:
        with closing(self._connect()) as db:
            room = self._room(db, room_id)
            rows = db.execute(
                "SELECT * FROM events WHERE room_id=? AND sequence>? AND entity IN ('note','task_grade','notebook_grade','viewpoint') ORDER BY sequence",
                (room_id, after),
            )
            changes = []
            for row in rows:
                changes.append({
                    "sequence": row["sequence"], "entity": row["entity"], "action": row["action"],
                    "submission_handle": row["submission_handle"], "resource_id": row["resource_id"],
                    "resource": json.loads(row["after_json"]) if row["after_json"] else None,
                })
            return {"sequence": room["sequence"], "changes": changes}

    def put_note(self, room_id: str, handle: str, note_id: str, value: Any, actor: dict[str, Any], condition: str | None) -> dict[str, Any]:
        note_id = required_uuid(note_id, "note_id")
        if not isinstance(value, dict):
            raise ApiError(HTTPStatus.BAD_REQUEST, "Note must be an object")
        payload = dict(value.get("note", value))
        payload["runtime_note_id"] = note_id
        self._validate_note_payload(payload)
        with self.transaction() as db:
            self._ensure_mutable_submission(db, room_id, handle)
            row = db.execute(
                "SELECT * FROM notes WHERE room_id=? AND submission_handle=? AND id=?", (room_id, handle, note_id)
            ).fetchone()
            before = self._note_resource(row) if row else None
            self._check_condition(condition, row, before)
            timestamp = now_iso()
            version = 1 if row is None else row["version"] + 1
            if row is None:
                db.execute(
                    "INSERT INTO notes(room_id,submission_handle,id,version,payload,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                    (room_id, handle, note_id, version, compact_json(payload), timestamp, timestamp),
                )
                action = "created"
            else:
                db.execute(
                    "UPDATE notes SET version=?,payload=?,updated_at=? WHERE room_id=? AND submission_handle=? AND id=?",
                    (version, compact_json(payload), timestamp, room_id, handle, note_id),
                )
                action = "updated"
            saved = db.execute(
                "SELECT * FROM notes WHERE room_id=? AND submission_handle=? AND id=?", (room_id, handle, note_id)
            ).fetchone()
            resource = self._note_resource(saved)
            self._event(db, room_id, actor["actor"], actor["kind"], "note", action, handle, note_id, before, resource)
            return resource

    def delete_note(self, room_id: str, handle: str, note_id: str, actor: dict[str, Any], condition: str | None) -> dict[str, Any]:
        note_id = required_uuid(note_id, "note_id")
        with self.transaction() as db:
            self._ensure_mutable_submission(db, room_id, handle)
            row = db.execute(
                "SELECT * FROM notes WHERE room_id=? AND submission_handle=? AND id=?", (room_id, handle, note_id)
            ).fetchone()
            before = self._note_resource(row) if row else None
            self._check_condition(condition, row, before, require_existing=True)
            db.execute("DELETE FROM notes WHERE room_id=? AND submission_handle=? AND id=?", (room_id, handle, note_id))
            self._event(db, room_id, actor["actor"], actor["kind"], "note", "deleted", handle, note_id, before, None)
            removed = [note_id]
            changed = True
            while changed:
                changed = False
                dependents = list(db.execute("SELECT * FROM notes WHERE room_id=? AND submission_handle=?", (room_id, handle)))
                for dependent in dependents:
                    resource = self._note_resource(dependent)
                    payload = resource["note"]
                    anchors = payload.get("anchors", [])
                    next_anchors = [
                        anchor for anchor in anchors
                        if not (isinstance(anchor, dict) and anchor.get("target") == "note" and anchor.get("parent_runtime_note_id") in removed)
                    ]
                    if len(next_anchors) == len(anchors):
                        continue
                    if not next_anchors:
                        db.execute(
                            "DELETE FROM notes WHERE room_id=? AND submission_handle=? AND id=?", (room_id, handle, dependent["id"])
                        )
                        removed.append(dependent["id"])
                        self._event(db, room_id, actor["actor"], actor["kind"], "note", "cascade_deleted", handle, dependent["id"], resource, None)
                    else:
                        payload["anchors"] = next_anchors
                        version = dependent["version"] + 1
                        db.execute(
                            "UPDATE notes SET version=?,payload=?,updated_at=? WHERE room_id=? AND submission_handle=? AND id=?",
                            (version, compact_json(payload), now_iso(), room_id, handle, dependent["id"]),
                        )
                        saved = db.execute(
                            "SELECT * FROM notes WHERE room_id=? AND submission_handle=? AND id=?", (room_id, handle, dependent["id"])
                        ).fetchone()
                        self._event(db, room_id, actor["actor"], actor["kind"], "note", "cascade_updated", handle, dependent["id"], resource, self._note_resource(saved))
                    changed = True
            return {"deleted": True, "id": note_id, "cascade_deleted": removed[1:]}

    @staticmethod
    def _validate_note_payload(payload: dict[str, Any]) -> None:
        if payload.get("header") is not None and not isinstance(payload["header"], str):
            raise ApiError(HTTPStatus.BAD_REQUEST, "note.header must be a string")
        if payload.get("comment") is not None and not isinstance(payload["comment"], str):
            raise ApiError(HTTPStatus.BAD_REQUEST, "note.comment must be a string")
        anchors = payload.get("anchors")
        if not isinstance(anchors, list) or not anchors:
            raise ApiError(HTTPStatus.BAD_REQUEST, "note.anchors must be a non-empty array")
        for anchor in anchors:
            if not isinstance(anchor, dict) or not isinstance(anchor.get("target"), str):
                raise ApiError(HTTPStatus.BAD_REQUEST, "Every note anchor must have a target")
            if anchor.get("target") == "note":
                required_uuid(anchor.get("parent_runtime_note_id"), "parent_runtime_note_id")

    def put_task_grade(self, room_id: str, handle: str, task_id: str, value: Any, actor: dict[str, Any], condition: str | None) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise ApiError(HTTPStatus.BAD_REQUEST, "Grade must be an object")
        with self.transaction() as db:
            self._ensure_mutable_submission(db, room_id, handle)
            task = db.execute("SELECT * FROM tasks WHERE room_id=? AND id=?", (room_id, task_id)).fetchone()
            if task is None:
                raise ApiError(HTTPStatus.NOT_FOUND, "Task not found")
            grade_value = value["grade"] if isinstance(value.get("grade"), dict) else value
            payload = self._clean_grade(grade_value, maximum=task["points"], task=True)
            row = db.execute(
                "SELECT * FROM task_grades WHERE room_id=? AND submission_handle=? AND task_id=?", (room_id, handle, task_id)
            ).fetchone()
            before = self._grade_resource(row, "task") if row else None
            self._check_condition(condition, row, before)
            whole = db.execute(
                "SELECT * FROM notebook_grades WHERE room_id=? AND submission_handle=?", (room_id, handle)
            ).fetchone()
            if whole is not None and payload.get("source") != "automatic-no-diff":
                if value.get("replace_notebook_grade") is not True:
                    raise ApiError(HTTPStatus.CONFLICT, "A whole-notebook grade already exists", code="grade_mode_conflict")
                old_whole = self._grade_resource(whole, "notebook")
                db.execute("DELETE FROM notebook_grades WHERE room_id=? AND submission_handle=?", (room_id, handle))
                self._event(db, room_id, actor["actor"], actor["kind"], "notebook_grade", "replaced", handle, "notebook", old_whole, None)
            timestamp = now_iso()
            version = 1 if row is None else row["version"] + 1
            db.execute(
                "INSERT INTO task_grades(room_id,submission_handle,task_id,version,payload,updated_at) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(room_id,submission_handle,task_id) DO UPDATE SET version=excluded.version,payload=excluded.payload,updated_at=excluded.updated_at",
                (room_id, handle, task_id, version, compact_json(payload), timestamp),
            )
            saved = db.execute(
                "SELECT * FROM task_grades WHERE room_id=? AND submission_handle=? AND task_id=?", (room_id, handle, task_id)
            ).fetchone()
            resource = self._grade_resource(saved, "task")
            self._event(db, room_id, actor["actor"], actor["kind"], "task_grade", "created" if row is None else "updated", handle, task_id, before, resource)
            return resource

    def put_notebook_grade(self, room_id: str, handle: str, value: Any, actor: dict[str, Any], condition: str | None) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise ApiError(HTTPStatus.BAD_REQUEST, "Grade must be an object")
        with self.transaction() as db:
            self._ensure_mutable_submission(db, room_id, handle)
            maximum = db.execute("SELECT COALESCE(SUM(points),0) FROM tasks WHERE room_id=?", (room_id,)).fetchone()[0]
            grade_value = value["grade"] if isinstance(value.get("grade"), dict) else value
            payload = self._clean_grade(grade_value, maximum=maximum, task=False)
            row = db.execute(
                "SELECT * FROM notebook_grades WHERE room_id=? AND submission_handle=?", (room_id, handle)
            ).fetchone()
            before = self._grade_resource(row, "notebook") if row else None
            self._check_condition(condition, row, before)
            manual_rows = list(db.execute(
                "SELECT * FROM task_grades WHERE room_id=? AND submission_handle=?", (room_id, handle)
            ))
            manual_rows = [item for item in manual_rows if json.loads(item["payload"]).get("source") != "automatic-no-diff"]
            if manual_rows and value.get("replace_task_grades") is not True:
                raise ApiError(HTTPStatus.CONFLICT, "Manual task grades already exist", code="grade_mode_conflict")
            for item in manual_rows:
                old = self._grade_resource(item, "task")
                db.execute(
                    "DELETE FROM task_grades WHERE room_id=? AND submission_handle=? AND task_id=?", (room_id, handle, item["task_id"])
                )
                self._event(db, room_id, actor["actor"], actor["kind"], "task_grade", "replaced", handle, item["task_id"], old, None)
            timestamp = now_iso()
            version = 1 if row is None else row["version"] + 1
            db.execute(
                "INSERT INTO notebook_grades(room_id,submission_handle,version,payload,updated_at) VALUES(?,?,?,?,?) "
                "ON CONFLICT(room_id,submission_handle) DO UPDATE SET version=excluded.version,payload=excluded.payload,updated_at=excluded.updated_at",
                (room_id, handle, version, compact_json(payload), timestamp),
            )
            saved = db.execute(
                "SELECT * FROM notebook_grades WHERE room_id=? AND submission_handle=?", (room_id, handle)
            ).fetchone()
            resource = self._grade_resource(saved, "notebook")
            self._event(db, room_id, actor["actor"], actor["kind"], "notebook_grade", "created" if row is None else "updated", handle, "notebook", before, resource)
            return resource

    def delete_grade(self, room_id: str, handle: str, task_id: str | None, actor: dict[str, Any], condition: str | None) -> dict[str, Any]:
        table = "task_grades" if task_id is not None else "notebook_grades"
        entity = "task_grade" if task_id is not None else "notebook_grade"
        with self.transaction() as db:
            self._ensure_mutable_submission(db, room_id, handle)
            if task_id is None:
                row = db.execute(f"SELECT * FROM {table} WHERE room_id=? AND submission_handle=?", (room_id, handle)).fetchone()
            else:
                row = db.execute(f"SELECT * FROM {table} WHERE room_id=? AND submission_handle=? AND task_id=?", (room_id, handle, task_id)).fetchone()
            before = self._grade_resource(row, "task" if task_id is not None else "notebook") if row else None
            self._check_condition(condition, row, before, require_existing=True)
            if task_id is None:
                db.execute(f"DELETE FROM {table} WHERE room_id=? AND submission_handle=?", (room_id, handle))
            else:
                db.execute(f"DELETE FROM {table} WHERE room_id=? AND submission_handle=? AND task_id=?", (room_id, handle, task_id))
            resource_id = task_id or "notebook"
            self._event(db, room_id, actor["actor"], actor["kind"], entity, "deleted", handle, resource_id, before, None)
            return {"deleted": True, "resource_id": resource_id}

    @staticmethod
    def _clean_grade(value: Any, *, maximum: float, task: bool) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise ApiError(HTTPStatus.BAD_REQUEST, "grade must be an object")
        grade = value.get("grade")
        try:
            numeric_grade = float(grade)
            numeric_maximum = float(maximum)
        except (TypeError, ValueError, OverflowError):
            numeric_grade = numeric_maximum = math.nan
        if (
            isinstance(grade, bool)
            or not isinstance(grade, (int, float))
            or not math.isfinite(numeric_grade)
            or not math.isfinite(numeric_maximum)
            or not 0 <= numeric_grade <= numeric_maximum
        ):
            raise ApiError(HTTPStatus.BAD_REQUEST, f"grade must be between 0 and {maximum:g}")
        comment = value.get("comment", "")
        if not isinstance(comment, str):
            raise ApiError(HTTPStatus.BAD_REQUEST, "grade.comment must be a string")
        source = value.get("source", "manual-task" if task else "manual-notebook")
        allowed = {"manual-task", "automatic-no-diff"} if task else {"manual-notebook"}
        if source not in allowed:
            raise ApiError(HTTPStatus.BAD_REQUEST, "Unsupported grade source")
        result = {
            "grade": numeric_grade, "comment": comment, "source": source,
            "graded_at": value.get("graded_at") or value.get("gradedAt") or now_iso(),
        }
        if not task:
            declared_maximum = value.get("maximum", maximum)
            try:
                numeric_declared_maximum = float(declared_maximum)
            except (TypeError, ValueError, OverflowError):
                numeric_declared_maximum = math.nan
            if (
                isinstance(declared_maximum, bool)
                or not isinstance(declared_maximum, (int, float))
                or not math.isfinite(numeric_declared_maximum)
                or not numeric_grade <= numeric_declared_maximum <= numeric_maximum
            ):
                raise ApiError(HTTPStatus.BAD_REQUEST, "Invalid whole-notebook maximum")
            result["maximum"] = numeric_declared_maximum
        return result

    def _ensure_mutable_submission(self, db: sqlite3.Connection, room_id: str, handle: str) -> None:
        room = self._room(db, room_id)
        if room["status"] != "active":
            raise ApiError(HTTPStatus.LOCKED, "Room is not active", code="room_inactive")
        exists = db.execute(
            "SELECT 1 FROM notebooks WHERE room_id=? AND role='student' AND submission_handle=?", (room_id, handle)
        ).fetchone()
        if exists is None:
            raise ApiError(HTTPStatus.NOT_FOUND, "Submission not found")

    @staticmethod
    def _check_condition(condition: str | None, row: sqlite3.Row | None, current: dict[str, Any] | None, *, require_existing: bool = False) -> None:
        if row is None:
            if require_existing:
                raise ApiError(HTTPStatus.CONFLICT, "Resource no longer exists", code="stale_write", extra={"current": None})
            if condition != "*":
                raise ApiError(HTTPStatus.CONFLICT, "Use If-None-Match: * when creating a resource", code="stale_write", extra={"current": None})
            return
        expected = f'"{row["version"]}"'
        if condition != expected:
            raise ApiError(HTTPStatus.CONFLICT, "Resource has changed", code="stale_write", extra={"current": current})

    def admin_manifest(self, room_id: str) -> dict[str, Any]:
        with closing(self._connect()) as db:
            room = self._room(db, room_id)
            notebooks = []
            for notebook in db.execute("SELECT * FROM notebooks WHERE room_id=? ORDER BY position", (room_id,)):
                cells = [dict(cell) for cell in db.execute(
                    "SELECT cell_index,cell_id,cell_type,source FROM notebook_cells WHERE notebook_id=? ORDER BY cell_index", (notebook["id"],)
                )]
                notebooks.append({
                    "id": notebook["id"], "role": notebook["role"], "submission_handle": notebook["submission_handle"],
                    "student_name": notebook["student_name"], "notebook_name": notebook["notebook_name"],
                    "sha256": notebook["sha256"], "position": notebook["position"], "cells": cells,
                })
            return {
                "room": {key: room[key] for key in ("id", "name", "status", "sequence", "created_at", "finalized_at")},
                "notebooks": notebooks,
                "tasks": [self._public_task(row) for row in db.execute("SELECT * FROM tasks WHERE room_id=? ORDER BY position", (room_id,))],
            }

    def events(self, room_id: str) -> dict[str, Any]:
        with closing(self._connect()) as db:
            self._room(db, room_id)
            return {"events": [
                {
                    "sequence": row["sequence"], "actor": row["actor"], "actor_kind": row["actor_kind"],
                    "entity": row["entity"], "action": row["action"], "submission_handle": row["submission_handle"],
                    "resource_id": row["resource_id"],
                    "before": json.loads(row["before_json"]) if row["before_json"] else None,
                    "after": json.loads(row["after_json"]) if row["after_json"] else None,
                    "created_at": row["created_at"],
                }
                for row in db.execute("SELECT * FROM events WHERE room_id=? ORDER BY sequence", (room_id,))
            ]}

    def list_rooms(self) -> dict[str, Any]:
        with closing(self._connect()) as db:
            return {"rooms": [dict(row) for row in db.execute(
                "SELECT id,name,status,sequence,created_at,finalized_at FROM rooms ORDER BY created_at DESC"
            )]}

    def deployment_events(self) -> dict[str, Any]:
        with closing(self._connect()) as db:
            return {"events": [
                {
                    "id": row["id"], "room_id": row["room_id"], "actor": row["actor"],
                    "action": row["action"],
                    "before": json.loads(row["before_json"]) if row["before_json"] else None,
                    "created_at": row["created_at"],
                }
                for row in db.execute("SELECT * FROM deployment_events ORDER BY id")
            ]}

    def set_status(self, room_id: str, status: str, actor: str) -> dict[str, Any]:
        if status not in {"active", "archived"}:
            raise ApiError(HTTPStatus.BAD_REQUEST, "Unsupported room status")
        with self.transaction() as db:
            room = self._room(db, room_id)
            if room["status"] == "draft":
                raise ApiError(HTTPStatus.CONFLICT, "Draft rooms cannot be archived")
            before = {"status": room["status"]}
            db.execute("UPDATE rooms SET status=? WHERE id=?", (status, room_id))
            self._event(db, room_id, actor, "admin", "room", "archived" if status == "archived" else "restored", None, room_id, before, {"status": status})
            return {"id": room_id, "status": status}

    def rotate_invitation(self, room_id: str, actor: str) -> dict[str, Any]:
        invitation = new_token()
        with self.transaction() as db:
            room = self._room(db, room_id)
            if room["status"] == "draft":
                raise ApiError(HTTPStatus.CONFLICT, "Finalize the room first")
            db.execute(
                "UPDATE rooms SET invitation_digest=?,session_generation=session_generation+1 WHERE id=?",
                (token_digest(invitation), room_id),
            )
            self._event(db, room_id, actor, "admin", "room", "invitation_rotated", None, room_id, None, None)
        return {"id": room_id, "invitation": invitation}

    def rotate_admin_credential(self, room_id: str, actor: str) -> dict[str, Any]:
        admin_token = new_token()
        with self.transaction() as db:
            self._room(db, room_id)
            db.execute("UPDATE rooms SET admin_digest=? WHERE id=?", (token_digest(admin_token), room_id))
            self._event(db, room_id, actor, "admin", "room", "admin_credential_rotated", None, room_id, None, None)
        return {"id": room_id, "admin_token": admin_token}

    def delete_room(self, room_id: str, actor: str) -> dict[str, Any]:
        with self.transaction() as db:
            room = self._room(db, room_id)
            before = {key: room[key] for key in ("id", "name", "status", "sequence", "created_at", "finalized_at")}
            db.execute(
                "INSERT INTO deployment_events(room_id,actor,action,before_json,created_at) VALUES(?,?,?,?,?)",
                (room_id, required_text(actor, "actor", maximum=200), "room_permanently_deleted", compact_json(before), now_iso()),
            )
            db.execute("DELETE FROM rooms WHERE id=?", (room_id,))
        return {"deleted": True, "id": room_id}

    def _event(
        self, db: sqlite3.Connection, room_id: str, actor: str, actor_kind: str, entity: str, action: str,
        handle: str | None, resource_id: str | None, before: Any, after: Any,
    ) -> int:
        room = self._room(db, room_id)
        sequence = int(room["sequence"]) + 1
        db.execute("UPDATE rooms SET sequence=? WHERE id=?", (sequence, room_id))
        db.execute(
            "INSERT INTO events(room_id,sequence,actor,actor_kind,entity,action,submission_handle,resource_id,before_json,after_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                room_id, sequence, required_text(actor, "actor", maximum=200), actor_kind, entity, action, handle, resource_id,
                compact_json(before) if before is not None else None,
                compact_json(after) if after is not None else None,
                now_iso(),
            ),
        )
        return sequence


def bearer(headers: Any) -> str:
    value = headers.get("Authorization", "")
    if not value.startswith("Bearer ") or not value[7:].strip():
        raise ApiError(HTTPStatus.UNAUTHORIZED, "A bearer token is required", code="token_required")
    return value[7:].strip()


def make_handler(
    store: RoomStore,
    docs_root: Path,
    *,
    deployment_admin_token: str | None = None,
    secure_cookies: bool = False,
):
    class Handler(BaseHTTPRequestHandler):
        server_version = "MultiNotebookRooms/1"

        def _json(self, status: int, value: Any, *, headers: dict[str, str] | None = None) -> None:
            payload = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for key, header_value in (headers or {}).items():
                self.send_header(key, header_value)
            self.end_headers()
            self.wfile.write(payload)

        def _error(self, error: ApiError) -> None:
            self._json(error.status, {"error": error.code, "message": str(error), **error.extra})

        def _body(self) -> Any:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError as error:
                raise ApiError(HTTPStatus.BAD_REQUEST, "Invalid Content-Length") from error
            if length <= 0:
                raise ApiError(HTTPStatus.BAD_REQUEST, "Request body is required")
            if length > MAX_REQUEST_BYTES:
                raise ApiError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Request body is too large")
            try:
                return json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                raise ApiError(HTTPStatus.BAD_REQUEST, "Request body must be valid JSON") from error

        def _room_session(self, room_id: str) -> dict[str, Any]:
            token = None
            authorization = self.headers.get("Authorization", "")
            if authorization.startswith("Bearer "):
                token = authorization[7:].strip()
            if not token:
                try:
                    cookie = SimpleCookie(self.headers.get("Cookie", ""))
                    morsel = cookie.get(session_cookie_name(room_id))
                    token = morsel.value if morsel else None
                except CookieError:
                    token = None
            if not token:
                raise ApiError(HTTPStatus.UNAUTHORIZED, "A valid room session is required", code="session_required")
            return store.verify_session(token, room_id)

        def _admin(self, room_id: str) -> None:
            store.check_admin(room_id, bearer(self.headers), deployment_admin_token)

        def _deployment_admin(self) -> str:
            if not deployment_admin_token or not hmac.compare_digest(bearer(self.headers), deployment_admin_token):
                raise ApiError(HTTPStatus.UNAUTHORIZED, "Deployment administrator access is required", code="deployment_admin_required")
            return required_text(self.headers.get("X-Actor-Name"), "X-Actor-Name", maximum=200)

        def _actor(self, room_id: str) -> dict[str, Any]:
            return self._room_session(room_id)

        def _serve_asset(self, raw_path: str) -> None:
            relative = raw_path
            if relative in {"/rooms/admin", "/rooms/admin/"}:
                relative = "/multi-notebook-rooms-admin.html"
            elif relative in {"/rooms", "/rooms/"} or re.fullmatch(r"/rooms/[0-9a-f-]{36}", relative):
                relative = "/multi-notebook-grader.html"
            elif relative.startswith("/rooms/"):
                relative = "/" + relative.removeprefix("/rooms/")
            target = (docs_root / unquote(relative).lstrip("/")).resolve()
            try:
                target.relative_to(docs_root)
            except ValueError:
                raise ApiError(HTTPStatus.NOT_FOUND, "File not found")
            if not target.is_file():
                raise ApiError(HTTPStatus.NOT_FOUND, "File not found")
            payload = target.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", mimetypes.guess_type(target.name)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:  # noqa: N802
            try:
                parsed = urlparse(self.path)
                if parsed.path == "/rooms":
                    location = "/rooms/" + (f"?{parsed.query}" if parsed.query else "")
                    self.send_response(HTTPStatus.PERMANENT_REDIRECT)
                    self.send_header("Location", location)
                    self.send_header("Content-Length", "0")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    return
                path = parsed.path.rstrip("/") or "/"
                match = re.fullmatch(r"/api/v1/rooms/([0-9a-f-]{36})/workspace", path)
                if match:
                    room_id = match.group(1)
                    self._room_session(room_id)
                    self._json(HTTPStatus.OK, store.workspace(room_id))
                    return
                match = re.fullmatch(r"/api/v1/rooms/([0-9a-f-]{36})/changes", path)
                if match:
                    room_id = match.group(1)
                    self._room_session(room_id)
                    query = dict(item.split("=", 1) if "=" in item else (item, "") for item in parsed.query.split("&") if item)
                    try:
                        after = max(0, int(query.get("after", "0")))
                    except ValueError as error:
                        raise ApiError(HTTPStatus.BAD_REQUEST, "after must be an integer") from error
                    self._json(HTTPStatus.OK, store.changes(room_id, after))
                    return
                match = re.fullmatch(r"/api/v1/rooms/([0-9a-f-]{36})/admin/manifest", path)
                if match:
                    self._admin(match.group(1))
                    self._json(HTTPStatus.OK, store.admin_manifest(match.group(1)))
                    return
                match = re.fullmatch(r"/api/v1/rooms/([0-9a-f-]{36})/admin/events", path)
                if match:
                    self._admin(match.group(1))
                    self._json(HTTPStatus.OK, store.events(match.group(1)))
                    return
                if path == "/api/v1/admin/rooms":
                    self._deployment_admin()
                    self._json(HTTPStatus.OK, store.list_rooms())
                    return
                if path == "/api/v1/admin/events":
                    self._deployment_admin()
                    self._json(HTTPStatus.OK, store.deployment_events())
                    return
                if parsed.path.startswith("/rooms"):
                    self._serve_asset(parsed.path)
                    return
                raise ApiError(HTTPStatus.NOT_FOUND, "Endpoint not found")
            except ApiError as error:
                self._error(error)

        def do_POST(self) -> None:  # noqa: N802
            try:
                path = urlparse(self.path).path.rstrip("/")
                if path == "/api/v1/rooms":
                    value = self._body()
                    self._json(HTTPStatus.CREATED, store.create_room(value.get("name") if isinstance(value, dict) else None))
                    return
                match = re.fullmatch(r"/api/v1/rooms/([0-9a-f-]{36})/(finalize|access)", path)
                if match and match.group(2) == "finalize":
                    room_id = match.group(1)
                    self._admin(room_id)
                    value = self._body()
                    actor = required_text(value.get("actor") if isinstance(value, dict) else None, "actor", maximum=200)
                    self._json(HTTPStatus.OK, store.finalize_room(room_id, actor))
                    return
                if match and match.group(2) == "access":
                    room_id = match.group(1)
                    result = store.access(room_id, bearer(self.headers), self._body())
                    headers = {}
                    if result["session_type"] == "browser":
                        secure = "; Secure" if secure_cookies else ""
                        headers["Set-Cookie"] = (
                            f"{session_cookie_name(room_id)}={result['token']}; "
                            f"Path=/api/v1/rooms/{room_id}; Max-Age={TOKEN_TTL_SECONDS}; "
                            f"HttpOnly; SameSite=Strict{secure}"
                        )
                    response = dict(result)
                    if result["session_type"] == "browser":
                        response.pop("token", None)
                    self._json(HTTPStatus.OK, response, headers=headers)
                    return
                match = re.fullmatch(r"/api/v1/rooms/([0-9a-f-]{36})/viewpoint", path)
                if match:
                    room_id = match.group(1)
                    actor = self._actor(room_id)
                    if actor.get("kind") != "agent":
                        raise ApiError(
                            HTTPStatus.FORBIDDEN,
                            "Only an agent room session may control the shared viewpoint",
                            code="agent_required",
                        )
                    self._json(HTTPStatus.OK, store.set_viewpoint(room_id, self._body(), actor))
                    return
                match = re.fullmatch(r"/api/v1/rooms/([0-9a-f-]{36})/admin/(archive|restore|rotate-invitation|rotate-admin-credential)", path)
                if match:
                    room_id, action = match.groups()
                    self._admin(room_id)
                    value = self._body()
                    actor = required_text(value.get("actor") if isinstance(value, dict) else None, "actor", maximum=200)
                    if action == "rotate-invitation":
                        result = store.rotate_invitation(room_id, actor)
                    elif action == "rotate-admin-credential":
                        result = store.rotate_admin_credential(room_id, actor)
                    else:
                        result = store.set_status(room_id, "archived" if action == "archive" else "active", actor)
                    self._json(HTTPStatus.OK, result)
                    return
                raise ApiError(HTTPStatus.NOT_FOUND, "Endpoint not found")
            except ApiError as error:
                self._error(error)

        def do_PUT(self) -> None:  # noqa: N802
            try:
                path = urlparse(self.path).path.rstrip("/")
                match = re.fullmatch(r"/api/v1/rooms/([0-9a-f-]{36})/admin/manifest", path)
                if match:
                    room_id = match.group(1)
                    self._admin(room_id)
                    value = self._body()
                    actor = required_text(value.get("actor") if isinstance(value, dict) else None, "actor", maximum=200)
                    self._json(HTTPStatus.OK, store.setup_room(room_id, value, actor))
                    return
                note_match = re.fullmatch(r"/api/v1/rooms/([0-9a-f-]{36})/submissions/([^/]+)/notes/([0-9a-f-]{36})", path)
                if note_match:
                    room_id, handle, note_id = note_match.groups()
                    actor = self._actor(room_id)
                    resource = store.put_note(room_id, handle, note_id, self._body(), actor, self.headers.get("If-Match") or self.headers.get("If-None-Match"))
                    self._json(HTTPStatus.OK, resource, headers={"ETag": f'"{resource["version"]}"'})
                    return
                grade_match = re.fullmatch(r"/api/v1/rooms/([0-9a-f-]{36})/submissions/([^/]+)/(task-grades/([^/]+)|notebook-grade)", path)
                if grade_match:
                    room_id, handle, kind, task_id = grade_match.groups()
                    actor = self._actor(room_id)
                    condition = self.headers.get("If-Match") or self.headers.get("If-None-Match")
                    if kind == "notebook-grade":
                        resource = store.put_notebook_grade(room_id, handle, self._body(), actor, condition)
                    else:
                        resource = store.put_task_grade(room_id, handle, task_id, self._body(), actor, condition)
                    self._json(HTTPStatus.OK, resource, headers={"ETag": f'"{resource["version"]}"'})
                    return
                raise ApiError(HTTPStatus.NOT_FOUND, "Endpoint not found")
            except ApiError as error:
                self._error(error)

        def do_DELETE(self) -> None:  # noqa: N802
            try:
                path = urlparse(self.path).path.rstrip("/")
                match = re.fullmatch(r"/api/v1/admin/rooms/([0-9a-f-]{36})", path)
                if match:
                    actor = self._deployment_admin()
                    self._json(HTTPStatus.OK, store.delete_room(match.group(1), actor))
                    return
                note_match = re.fullmatch(r"/api/v1/rooms/([0-9a-f-]{36})/submissions/([^/]+)/notes/([0-9a-f-]{36})", path)
                if note_match:
                    room_id, handle, note_id = note_match.groups()
                    result = store.delete_note(room_id, handle, note_id, self._actor(room_id), self.headers.get("If-Match"))
                    self._json(HTTPStatus.OK, result)
                    return
                grade_match = re.fullmatch(r"/api/v1/rooms/([0-9a-f-]{36})/submissions/([^/]+)/(task-grades/([^/]+)|notebook-grade)", path)
                if grade_match:
                    room_id, handle, kind, task_id = grade_match.groups()
                    result = store.delete_grade(room_id, handle, task_id if kind != "notebook-grade" else None, self._actor(room_id), self.headers.get("If-Match"))
                    self._json(HTTPStatus.OK, result)
                    return
                raise ApiError(HTTPStatus.NOT_FOUND, "Endpoint not found")
            except ApiError as error:
                self._error(error)

        def log_message(self, format: str, *args: Any) -> None:
            message = format % args
            message = re.sub(r"(?i)(authorization:\s*bearer\s+)[^\s\"]+", r"\1[redacted]", message)
            message = re.sub(r"(?i)([?&]invitation=)[^&#\s\"]*", r"\1[redacted]", message)
            print(f"{self.address_string()} - {message}")

    return Handler


def read_secret(path: str | None, label: str, *, required: bool = False) -> str | None:
    if not path:
        if required:
            raise ValueError(f"{label} is required")
        return None
    value = Path(path).expanduser().read_text(encoding="utf-8").strip()
    if len(value) < 32:
        raise ValueError(f"{label} must contain at least 32 characters")
    return value


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, help="SQLite database path")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=4174)
    parser.add_argument("--session-secret-file", help="Persistent HMAC secret file")
    parser.add_argument("--admin-token-file", help="Deployment-wide administrator token file")
    parser.add_argument("--secure-cookies", action="store_true", help="Mark browser session cookies Secure")
    args = parser.parse_args()
    try:
        session_secret = read_secret(args.session_secret_file, "session secret", required=bool(args.secure_cookies)) or new_token()
        admin_token = read_secret(args.admin_token_file, "administrator token")
    except ValueError as error:
        parser.error(str(error))
    store = RoomStore(args.database, session_secret)
    docs_root = Path(__file__).resolve().parents[1] / "docs"
    server = ThreadingHTTPServer(
        (args.host, args.port),
        make_handler(store, docs_root, deployment_admin_token=admin_token, secure_cookies=args.secure_cookies),
    )
    print(f"Multi-notebook rooms: http://{args.host}:{server.server_port}/rooms/")
    print(f"Database: {store.database_path}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
