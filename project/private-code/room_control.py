#!/usr/bin/env python3
"""Perform restricted agent actions in a multi-notebook grading room."""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


class ControlError(RuntimeError):
    """An expected, user-facing room-control error."""


def read_session(path_value: str) -> dict[str, Any]:
    path = Path(path_value).expanduser().resolve()
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ControlError(f"Could not read session file: {path}") from error
    except json.JSONDecodeError as error:
        raise ControlError(f"Session file is not valid JSON: {path}") from error
    if not isinstance(value, dict) or value.get("format") != "multi-notebook-room-agent-session":
        raise ControlError("The session file is not a multi-notebook room agent session.")
    if value.get("version") != 1:
        raise ControlError("The session file uses an unsupported version.")
    for key in ("base_url", "room_id", "token", "notebooks"):
        if key not in value:
            raise ControlError(f"The session file is missing {key}.")
    if not all(isinstance(value[key], str) and value[key] for key in ("base_url", "room_id", "token")):
        raise ControlError("The session file contains an invalid room or token.")
    if not isinstance(value["notebooks"], list):
        raise ControlError("The session file contains an invalid notebook mapping.")
    return value


def normalize_position(raw_value: str) -> dict[str, Any]:
    raw = str(raw_value or "").strip()
    if not raw:
        raise ControlError("Position is required.")
    try:
        value: Any = json.loads(raw)
    except json.JSONDecodeError:
        parts = [part.strip() for part in raw.split(":")]
        if len(parts) not in {1, 2}:
            raise ControlError("Position must be JSON or LOGICAL_INDEX[:PROGRESS].")
        try:
            value = {"logicalIndex": int(parts[0])}
            if len(parts) == 2:
                value["progress"] = float(parts[1])
        except ValueError as error:
            raise ControlError("Position must be JSON or LOGICAL_INDEX[:PROGRESS].") from error
    if isinstance(value, int) and not isinstance(value, bool):
        value = {"logicalIndex": value}
    if not isinstance(value, dict):
        raise ControlError("Position must be an object with logicalIndex and optional progress.")
    logical = value.get("logicalIndex", value.get("logical_index"))
    if isinstance(logical, bool) or not isinstance(logical, int) or logical < 0:
        raise ControlError("Position logicalIndex must be a non-negative integer.")
    progress = value.get("progress", 0)
    if isinstance(progress, bool) or not isinstance(progress, (int, float)) or not 0 <= float(progress) <= 1:
        raise ControlError("Position progress must be a number from 0 to 1.")
    result: dict[str, Any] = {"logicalIndex": logical, "progress": float(progress)}
    cell_id = value.get("cellId", value.get("cell_id"))
    if cell_id is not None:
        if not isinstance(cell_id, str) or not cell_id.strip():
            raise ControlError("Position cellId must be a non-empty string.")
        result["cellId"] = cell_id.strip()
    return result


def student_handle(session: dict[str, Any], student_value: str) -> str:
    requested = Path(student_value).expanduser().resolve()
    matches = []
    for item in session["notebooks"]:
        if not isinstance(item, dict) or item.get("role") != "student":
            continue
        raw_path = item.get("path")
        handle = item.get("submission_handle")
        if not isinstance(raw_path, str) or not isinstance(handle, str) or not handle:
            continue
        if Path(raw_path).expanduser().resolve() == requested:
            matches.append(handle)
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise ControlError(f"Student notebook is not present in the session mapping: {requested}")
    raise ControlError(f"Student notebook is ambiguous in the session mapping: {requested}")


def request_viewpoint(session: dict[str, Any], handle: str, position: dict[str, Any], timeout: float) -> dict[str, Any]:
    if timeout <= 0:
        raise ControlError("Timeout must be greater than zero.")
    endpoint = (
        session["base_url"].rstrip("/")
        + "/api/v1/rooms/"
        + session["room_id"]
        + "/viewpoint"
    )
    body = json.dumps({"submission_handle": handle, "position": position}, separators=(",", ":")).encode("utf-8")
    request = urllib.request.Request(endpoint, data=body, method="POST", headers={
        "Accept": "application/json",
        "Authorization": "Bearer " + session["token"],
        "Content-Type": "application/json",
        "User-Agent": "matrix-grader-room-control/1",
    })
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            value = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        try:
            failure = json.loads(error.read().decode("utf-8"))
            message = str(failure.get("message") or "Request failed")
        except (UnicodeDecodeError, json.JSONDecodeError, AttributeError):
            message = "Request failed"
        raise ControlError(f"Room viewpoint update failed (HTTP {error.code}): {message}") from error
    except urllib.error.URLError as error:
        raise ControlError(f"Could not reach the grading-room host: {error.reason}") from error
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ControlError("The grading-room host returned an unreadable response.") from error
    if not isinstance(value, dict) or not isinstance(value.get("viewpoint"), dict):
        raise ControlError("The grading-room host returned an invalid viewpoint response.")
    return value


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    commands = result.add_subparsers(dest="command", required=True)
    viewpoint = commands.add_parser("viewpoint", help="move the shared grader viewpoint")
    viewpoint.add_argument("--session-file", required=True, help="private JSON file produced by join_multi_notebook_room.py")
    viewpoint.add_argument("--student", required=True, help="exact local student .ipynb path from the session mapping")
    viewpoint.add_argument("--position", required=True, help="JSON position, or LOGICAL_INDEX[:PROGRESS]")
    viewpoint.add_argument("--timeout", type=float, default=30.0, help="HTTP timeout in seconds (default: 30)")
    return result


def run_viewpoint(arguments: argparse.Namespace) -> dict[str, Any]:
    session = read_session(arguments.session_file)
    handle = student_handle(session, arguments.student)
    position = normalize_position(arguments.position)
    return request_viewpoint(session, handle, position, float(arguments.timeout))


def main() -> None:
    try:
        arguments = parser().parse_args()
        if arguments.command == "viewpoint":
            result = run_viewpoint(arguments)
            position = result["viewpoint"]
            print(
                "Shared viewpoint updated: logicalIndex={} progress={:.3f}".format(
                    position["logicalIndex"], position["progress"]
                )
            )
    except ControlError as error:
        print(f"error: {error}", file=sys.stderr)
        raise SystemExit(2) from error


if __name__ == "__main__":
    main()
