#!/usr/bin/env python3
"""Read and change a Batch Notebook Review room through its restricted agent API."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any


class ControlError(RuntimeError):
    """An expected room-control error, optionally carrying a server response."""

    def __init__(self, message: str, *, status: int | None = None, detail: Any = None):
        super().__init__(message)
        self.status = status
        self.detail = detail


def parse_room_url(value: str) -> tuple[str, str]:
    parsed = urllib.parse.urlsplit(str(value or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.query or parsed.fragment:
        raise ControlError("Room link must be a complete http:// or https:// URL without a query or fragment.")
    if parsed.username is not None or parsed.password is not None:
        raise ControlError("Room link must not contain URL credentials.")
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 2 or parts[-2] != "rooms" or not parts[-1]:
        raise ControlError("Room link must end in /rooms/<ROOM_ID>.")
    prefix = "/" + "/".join(parts[:-2]) if len(parts) > 2 else ""
    base_url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, prefix, "", "")).rstrip("/")
    return base_url, parts[-1]


def read_notebook(path_value: str, client_id: str) -> tuple[Path, dict[str, str]]:
    path = Path(path_value).expanduser().resolve()
    if path.suffix.lower() != ".ipynb":
        raise ControlError(f"Notebook must be an .ipynb file: {path}")
    try:
        raw = path.read_bytes()
        json.loads(raw.decode("utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ControlError(f"Could not read a valid UTF-8 notebook: {path}") from error
    return path, {"client_id": client_id, "name": path.name, "sha256": hashlib.sha256(raw).hexdigest()}


def load_payload(path_value: str) -> dict[str, Any]:
    path = Path(path_value).expanduser().resolve()
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ControlError(f"Could not read a valid JSON payload: {path}") from error
    if not isinstance(value, dict):
        raise ControlError("Mutation payload must be a JSON object.")
    return value


def request_json(
    url: str,
    method: str,
    token: str,
    *,
    value: Any = None,
    condition: str | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {token}"}
    data = None
    if value is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(value, ensure_ascii=False).encode("utf-8")
    if condition == "*":
        headers["If-None-Match"] = "*"
    elif condition is not None:
        headers["If-Match"] = f'"{condition}"'
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        try:
            with error:
                detail = json.loads(error.read().decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            detail = {"error": "http_error", "message": str(error)}
        message = detail.get("message", detail.get("error", str(error))) if isinstance(detail, dict) else str(error)
        raise ControlError(str(message), status=error.code, detail=detail) from error
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ControlError("Could not read a valid response from the room host.") from error
    if not isinstance(result, dict):
        raise ControlError("Room host returned an invalid response.")
    return result


class RoomClient:
    def __init__(self, arguments: argparse.Namespace):
        self.base_url, self.room_id = parse_room_url(arguments.room_url)
        self.timeout = arguments.timeout
        actor = str(arguments.actor).strip()
        invitation = str(arguments.invitation).strip()
        if not actor or not invitation:
            raise ControlError("Invitation and actor must not be empty.")
        if self.timeout <= 0:
            raise ControlError("Timeout must be greater than zero.")
        values = [arguments.base, *arguments.student_file]
        if len(values) < 2:
            raise ControlError("At least one student notebook is required.")
        pairs = [read_notebook(value, f"local-{index}") for index, value in enumerate(values)]
        if len({path for path, _record in pairs}) != len(pairs):
            raise ControlError("Each notebook path must be supplied exactly once.")
        self.paths = [path for path, _record in pairs]
        records = [record for _path, record in pairs]
        self._access_value = {"actor": actor, "session_type": "agent", "notebooks": records}
        self._invitation = invitation
        access = self._access()
        token = access.get("token")
        mappings = access.get("mappings")
        if not isinstance(token, str) or not token or not isinstance(mappings, list):
            raise ControlError("Room host did not return valid restricted agent access.")
        self.token = token
        by_id = {item.get("client_id"): item for item in mappings if isinstance(item, dict)}
        if set(by_id) != {record["client_id"] for record in records} or by_id["local-0"].get("role") != "base":
            raise ControlError("Room host did not map the complete notebook set.")
        self.handles: dict[Path, str] = {}
        for index, path in enumerate(self.paths[1:], 1):
            item = by_id[f"local-{index}"]
            handle = item.get("submission_handle")
            if item.get("role") != "student" or not isinstance(handle, str) or not handle:
                raise ControlError("A supplied student notebook did not map to a room submission.")
            self.handles[path] = handle

    def _access(self) -> dict[str, Any]:
        return request_json(
            self.url("access"),
            "POST",
            self._invitation,
            value=self._access_value,
            timeout=self.timeout,
        )

    def url(self, suffix: str) -> str:
        return f"{self.base_url}/api/v1/rooms/{urllib.parse.quote(self.room_id, safe='')}/{suffix.lstrip('/')}"

    def api(self, suffix: str, method: str = "GET", *, value: Any = None, condition: str | None = None) -> dict[str, Any]:
        try:
            return request_json(self.url(suffix), method, self.token, value=value, condition=condition, timeout=self.timeout)
        except ControlError as error:
            code = error.detail.get("error") if isinstance(error.detail, dict) else None
            if error.status != 401 or code != "session_required":
                raise
        access = self._access()
        token = access.get("token")
        if not isinstance(token, str) or not token:
            raise ControlError("Room host did not renew restricted agent access.")
        self.token = token
        return request_json(self.url(suffix), method, self.token, value=value, condition=condition, timeout=self.timeout)

    def workspace(self) -> dict[str, Any]:
        return self.api("workspace")

    def handle(self, path_value: str) -> str:
        path = Path(path_value).expanduser().resolve()
        try:
            return self.handles[path]
        except KeyError as error:
            raise ControlError("The selected student notebook is not in the exact joined notebook set.") from error

    def viewpoint(self, handle: str, position: dict[str, Any]) -> dict[str, Any]:
        return self.api("viewpoint", "POST", value={"submission_handle": handle, "position": position})


def find_current(workspace: dict[str, Any], kind: str, handle: str, resource_id: str | None) -> dict[str, Any] | None:
    collection = {
        "note": "notes",
        "task-grade": "task_grades",
        "notebook-grade": "notebook_grades",
    }[kind]
    for item in workspace.get(collection, []):
        if not isinstance(item, dict) or item.get("submission_handle") != handle:
            continue
        if kind == "note" and item.get("id") == resource_id:
            return item
        if kind == "task-grade" and item.get("task_id") == resource_id:
            return item
        if kind == "notebook-grade":
            return item
    return None


def quoted(value: str) -> str:
    return urllib.parse.quote(value, safe="")


def mutate(client: RoomClient, arguments: argparse.Namespace) -> dict[str, Any]:
    handle = client.handle(arguments.student)
    workspace = client.workspace()
    command = arguments.command
    if command.startswith("note-"):
        note_id = getattr(arguments, "note_id", None) or str(uuid.uuid4())
        current = find_current(workspace, "note", handle, note_id)
        suffix = f"submissions/{quoted(handle)}/notes/{quoted(note_id)}"
        if command == "note-create":
            if current is not None:
                raise ControlError("A note with that ID already exists.", detail={"current": current})
            payload = load_payload(arguments.payload)
            note = payload.get("note", payload)
            if not isinstance(note, dict):
                raise ControlError("Note payload must contain a note object.")
            note["runtime_note_id"] = note_id
            return client.api(suffix, "PUT", value={"note": note}, condition="*")
        if current is None:
            raise ControlError("The requested note does not exist.")
        if command == "note-update":
            payload = load_payload(arguments.payload)
            note = payload.get("note", payload)
            if not isinstance(note, dict):
                raise ControlError("Note payload must contain a note object.")
            note["runtime_note_id"] = note_id
            return client.api(suffix, "PUT", value={"note": note}, condition=str(current["version"]))
        return client.api(suffix, "DELETE", condition=str(current["version"]))
    if command.startswith("task-grade-"):
        current = find_current(workspace, "task-grade", handle, arguments.task_id)
        suffix = f"submissions/{quoted(handle)}/task-grades/{quoted(arguments.task_id)}"
    else:
        current = find_current(workspace, "notebook-grade", handle, None)
        suffix = f"submissions/{quoted(handle)}/notebook-grade"
    if command.endswith("-set"):
        payload = load_payload(arguments.payload)
        condition = str(current["version"]) if current is not None else "*"
        return client.api(suffix, "PUT", value=payload, condition=condition)
    if current is None:
        raise ControlError("The requested grade does not exist.")
    return client.api(suffix, "DELETE", condition=str(current["version"]))


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--room-url", required=True)
    result.add_argument("--invitation", required=True)
    result.add_argument("--actor", required=True)
    result.add_argument("--base", required=True)
    result.add_argument("--student-file", action="append", required=True, help="repeat for every student notebook")
    result.add_argument("--timeout", type=float, default=30.0)
    commands = result.add_subparsers(dest="command", required=True)
    commands.add_parser("workspace")
    viewpoint = commands.add_parser("viewpoint", help="move the grader viewpoint")
    viewpoint.add_argument("--student", required=True)
    viewpoint.add_argument("--position", required=True, help="JSON object, e.g. '{\"logicalIndex\": 12}'")
    changes = commands.add_parser("changes")
    changes.add_argument("--after", type=int, default=0)
    for name in ("note-create", "note-update", "note-delete"):
        command = commands.add_parser(name)
        command.add_argument("--student", required=True)
        if name != "note-create":
            command.add_argument("--note-id", required=True)
        else:
            command.add_argument("--note-id")
        if name != "note-delete":
            command.add_argument("--payload", required=True)
    for name in ("task-grade-set", "task-grade-delete"):
        command = commands.add_parser(name)
        command.add_argument("--student", required=True)
        command.add_argument("--task-id", required=True)
        if name.endswith("-set"):
            command.add_argument("--payload", required=True)
    for name in ("notebook-grade-set", "notebook-grade-delete"):
        command = commands.add_parser(name)
        command.add_argument("--student", required=True)
        if name.endswith("-set"):
            command.add_argument("--payload", required=True)
    return result


def run(arguments: argparse.Namespace) -> dict[str, Any]:
    client = RoomClient(arguments)
    if arguments.command == "workspace":
        return client.workspace()
    if arguments.command == "changes":
        if arguments.after < 0:
            raise ControlError("Change sequence must not be negative.")
        return client.api(f"changes?after={arguments.after}")
    if arguments.command == "viewpoint":
        try: position = json.loads(arguments.position)
        except json.JSONDecodeError as error: raise ControlError("--position must be a JSON object") from error
        if not isinstance(position, dict): raise ControlError("--position must be a JSON object")
        return client.viewpoint(client.handle(arguments.student), position)
    return mutate(client, arguments)


def main() -> None:
    try:
        value = run(parser().parse_args())
    except ControlError as error:
        failure = {"error": str(error)}
        if error.status is not None:
            failure["status"] = error.status
        if error.detail is not None:
            failure["detail"] = error.detail
        print(json.dumps(failure, ensure_ascii=False, indent=2), file=sys.stderr)
        raise SystemExit(3 if error.status == 409 else 2) from error
    print(json.dumps(value, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
