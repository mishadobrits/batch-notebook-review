#!/usr/bin/env python3
"""Create and finalize a Batch Notebook Review grading room."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from task_ranges import TaskRangeError, load_notebook, load_tasks, normalized_cells, source_text, validate_tasks


class CreateRoomError(RuntimeError):
    """An expected room-creation error."""


def prefilled_room_url(room_url: str, actor: str, invitation: str) -> str:
    """Build a fragment link so the invitation is not sent in HTTP requests."""
    return f"{room_url}#{urllib.parse.urlencode({'name': actor, 'invitation': invitation})}"


def manual_opening_result(value: dict[str, Any], status: str = "link_ready") -> dict[str, Any]:
    return {
        "status": status,
        "opened": False,
        "fully_opened": False,
        "prefilled_room_url": prefilled_room_url(value["room_url"], value["actor"], value["invitation"]),
        "instructions": [
            f"Select {value['base_notebook']} as the base notebook.",
            f"Select these student notebooks: {', '.join(value['student_notebooks'])}.",
            "Click Verify notebooks and open room.",
        ],
    }


def open_interface(value: dict[str, Any], arguments: argparse.Namespace) -> dict[str, Any]:
    """Open the room without placing its invitation on the browser command line."""
    if arguments.open_mode == "instructions":
        return manual_opening_result(value)
    node = arguments.node or shutil.which("node")
    if not node:
        result = manual_opening_result(value, "browser_failed")
        result["error"] = "Node.js is required for browser automation."
        return result
    command = [
        node,
        str(Path(__file__).with_name("open_room.mjs")),
        "--mode",
        arguments.open_mode,
        "--timeout",
        str(arguments.browser_timeout),
    ]
    if arguments.browser:
        command.extend(["--browser", arguments.browser])
    if arguments.headless_browser:
        command.append("--headless")
    if arguments.close_browser_after_ready:
        command.append("--close-after-ready")
    try:
        completed = subprocess.run(
            command,
            input=json.dumps(value, ensure_ascii=False),
            text=True,
            capture_output=True,
            timeout=arguments.browser_timeout + 30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        result = manual_opening_result(value, "browser_failed")
        result["error"] = "The browser automation process could not complete."
        return result
    if completed.returncode != 0:
        result = manual_opening_result(value, "browser_failed")
        result["error"] = completed.stderr.strip() or "The browser automation process failed."
        return result
    try:
        result = json.loads(completed.stdout)
    except json.JSONDecodeError:
        result = None
    if not isinstance(result, dict):
        fallback = manual_opening_result(value, "browser_failed")
        fallback["error"] = "The browser automation process returned an invalid response."
        return fallback
    return result


def clean_base_url(value: str) -> str:
    parsed = urllib.parse.urlsplit(str(value or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.query or parsed.fragment:
        raise CreateRoomError("Base URL must be a complete http:// or https:// URL without a query or fragment.")
    if parsed.username is not None or parsed.password is not None:
        raise CreateRoomError("Base URL must not contain URL credentials.")
    path = parsed.path.rstrip("/")
    if path == "/rooms":
        path = ""
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def read_notebook(path_value: str, label: str) -> tuple[Path, bytes]:
    path = Path(path_value).expanduser().resolve()
    if path.suffix.lower() != ".ipynb":
        raise CreateRoomError(f"{label.capitalize()} must be an .ipynb file: {path}")
    try:
        raw = path.read_bytes()
        json.loads(raw.decode("utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise CreateRoomError(f"Could not read a valid UTF-8 notebook: {path}") from error
    return path, raw


def student_name(path: Path) -> str:
    return path.name[:-len(path.suffix)]


def notebook_manifest(path: Path, raw: bytes) -> dict[str, Any]:
    """Describe a notebook without transferring outputs, metadata, or execution state."""
    notebook = json.loads(raw.decode("utf-8-sig"))
    cells = normalized_cells(notebook)
    return {
        "notebook_name": path.name,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "cells": [
            {
                "id": cell["id"],
                "cell_type": cell["cell_type"],
                "source": source_text(notebook["cells"][cell["index"]]),
            }
            for cell in cells
        ],
    }


def notebook_inputs(base_value: str, student_values: list[str]) -> tuple[tuple[Path, bytes], list[tuple[str, Path, bytes]]]:
    base = read_notebook(base_value, "base notebook")
    if not student_values:
        raise CreateRoomError("At least one student notebook is required.")
    students = []
    filenames: set[str] = set()
    names: set[str] = set()
    for value in student_values:
        path, raw = read_notebook(value, "student notebook")
        filename_key = path.name.casefold()
        name = student_name(path)
        name_key = name.casefold()
        if not name or filename_key in filenames or name_key in names:
            raise CreateRoomError("Student notebook filenames must derive unique non-empty names; rename the colliding files.")
        filenames.add(filename_key)
        names.add(name_key)
        students.append((name, path, raw))
    return base, students


def request_json(url: str, method: str, value: Any, timeout: float, token: str = "") -> dict[str, Any]:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        url,
        data=json.dumps(value, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        try:
            with error:
                detail = json.loads(error.read().decode("utf-8")).get("message", str(error))
        except (UnicodeDecodeError, json.JSONDecodeError):
            detail = str(error)
        raise CreateRoomError(f"Room host rejected the request: {detail}") from error
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as error:
        raise CreateRoomError("Could not read a valid response from the room host.") from error
    if not isinstance(result, dict):
        raise CreateRoomError("Room host returned an invalid response.")
    return result


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--base-url", required=True)
    result.add_argument("--room-name", required=True)
    result.add_argument("--actor", required=True)
    result.add_argument("--base", required=True)
    result.add_argument("--students", required=True, nargs="+")
    result.add_argument("--tasks", required=True)
    result.add_argument("--timeout", type=float, default=30.0)
    result.add_argument("--open-mode", required=True, choices=("automatic", "prefilled", "instructions"))
    result.add_argument("--browser", default="", help="Optional Chromium executable path")
    result.add_argument("--node", default="", help=argparse.SUPPRESS)
    result.add_argument("--browser-timeout", type=float, default=120.0)
    result.add_argument("--headless-browser", action="store_true", help=argparse.SUPPRESS)
    result.add_argument("--close-browser-after-ready", action="store_true", help=argparse.SUPPRESS)
    return result


def run(arguments: argparse.Namespace) -> dict[str, Any]:
    base_url = clean_base_url(arguments.base_url)
    actor = str(arguments.actor).strip()
    room_name = str(arguments.room_name).strip()
    if not actor or not room_name:
        raise CreateRoomError("Room name and actor must not be empty.")
    if arguments.timeout <= 0:
        raise CreateRoomError("Timeout must be greater than zero.")
    (base_path, base_raw), students = notebook_inputs(arguments.base, arguments.students)
    try:
        cells = normalized_cells(load_notebook(str(base_path)))
        tasks = validate_tasks(cells, load_tasks(arguments.tasks))
    except TaskRangeError as error:
        raise CreateRoomError(str(error)) from error
    created = request_json(f"{base_url}/api/v1/rooms", "POST", {"name": room_name}, arguments.timeout)
    room_id = created.get("id")
    admin = created.get("admin_token")
    if not isinstance(room_id, str) or not isinstance(admin, str) or not room_id or not admin:
        raise CreateRoomError("Room host did not return the room identifier and administrator credential.")
    manifest = {
        "actor": actor,
        "base": notebook_manifest(base_path, base_raw),
        "students": [
            {
                "student_name": name,
                **notebook_manifest(path, raw),
            }
            for name, path, raw in students
        ],
        "tasks": tasks,
    }
    request_json(f"{base_url}/api/v1/rooms/{room_id}/admin/manifest", "PUT", manifest, arguments.timeout, admin)
    finalized = request_json(
        f"{base_url}/api/v1/rooms/{room_id}/finalize", "POST", {"actor": actor}, arguments.timeout, admin
    )
    invitation = finalized.get("invitation")
    if not isinstance(invitation, str) or not invitation:
        raise CreateRoomError("Room host did not return the room invitation.")
    return {
        "room_url": f"{base_url}/rooms/{room_id}",
        "room_id": room_id,
        "administrator_credential": admin,
        "invitation": invitation,
        "actor": actor,
        "base_notebook": str(base_path),
        "student_notebooks": [str(path) for _name, path, _raw in students],
    }


def main() -> None:
    try:
        arguments = parser().parse_args()
        value = run(arguments)
        value["interface"] = open_interface(value, arguments)
    except CreateRoomError as error:
        print(f"error: {error}", file=sys.stderr)
        raise SystemExit(2) from error
    print(json.dumps(value, ensure_ascii=False, indent=2))
    if value["interface"].get("status") == "browser_failed":
        raise SystemExit(3)


if __name__ == "__main__":
    main()
