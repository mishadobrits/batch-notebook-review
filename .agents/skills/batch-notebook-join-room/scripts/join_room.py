#!/usr/bin/env python3
"""Validate access to a Batch Notebook Review room with an exact notebook set."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


class JoinRoomError(RuntimeError):
    """An expected room-join error."""


def parse_room_url(value: str) -> tuple[str, str, str]:
    parsed = urllib.parse.urlsplit(str(value or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.query or parsed.fragment:
        raise JoinRoomError("Room link must be a complete http:// or https:// URL without a query or fragment.")
    if parsed.username is not None or parsed.password is not None:
        raise JoinRoomError("Room link must not contain URL credentials.")
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 2 or parts[-2] != "rooms" or not parts[-1]:
        raise JoinRoomError("Room link must end in /rooms/<ROOM_ID>.")
    room_id = parts[-1]
    prefix = "/" + "/".join(parts[:-2]) if len(parts) > 2 else ""
    base_url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, prefix, "", "")).rstrip("/")
    room_url = f"{base_url}/rooms/{room_id}"
    return base_url, room_id, room_url


def notebook_record(path_value: str, client_id: str) -> tuple[Path, dict[str, str]]:
    path = Path(path_value).expanduser().resolve()
    if path.suffix.lower() != ".ipynb":
        raise JoinRoomError(f"Notebook must be an .ipynb file: {path}")
    try:
        raw = path.read_bytes()
        json.loads(raw.decode("utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise JoinRoomError(f"Could not read a valid UTF-8 notebook: {path}") from error
    return path, {
        "client_id": client_id,
        "name": path.name,
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


def notebook_set(base_value: str, student_values: list[str]) -> tuple[list[Path], list[dict[str, str]]]:
    if not student_values:
        raise JoinRoomError("At least one student notebook is required.")
    values = [base_value, *student_values]
    paths: list[Path] = []
    records: list[dict[str, str]] = []
    for index, value in enumerate(values):
        path, record = notebook_record(value, f"local-{index}")
        paths.append(path)
        records.append(record)
    if len(set(paths)) != len(paths):
        raise JoinRoomError("Each notebook path must be supplied exactly once.")
    return paths, records


def request_access(
    base_url: str,
    room_id: str,
    invitation: str,
    actor: str,
    records: list[dict[str, str]],
    timeout: float,
) -> dict[str, Any]:
    request = urllib.request.Request(
        f"{base_url}/api/v1/rooms/{urllib.parse.quote(room_id, safe='')}/access",
        data=json.dumps({"actor": actor, "session_type": "agent", "notebooks": records}).encode("utf-8"),
        headers={"Authorization": f"Bearer {invitation}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        try:
            with error:
                body = json.loads(error.read().decode("utf-8"))
            detail = body.get("message", body.get("error", str(error)))
        except (UnicodeDecodeError, json.JSONDecodeError):
            detail = str(error)
        raise JoinRoomError(f"Room access failed: {detail}") from error
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise JoinRoomError("Could not read a valid response from the room host.") from error
    if not isinstance(result, dict):
        raise JoinRoomError("Room host returned an invalid response.")
    return result


def validated_mappings(result: dict[str, Any], records: list[dict[str, str]]) -> list[dict[str, str]]:
    mappings = result.get("mappings")
    if not isinstance(mappings, list) or len(mappings) != len(records):
        raise JoinRoomError("Room host did not map the complete notebook set.")
    by_id = {item["client_id"]: item for item in mappings if isinstance(item, dict) and item.get("client_id")}
    if set(by_id) != {item["client_id"] for item in records}:
        raise JoinRoomError("Room host returned incomplete notebook mappings.")
    if by_id["local-0"].get("role") != "base":
        raise JoinRoomError("The supplied base notebook did not map to the room base notebook.")
    for record in records[1:]:
        item = by_id[record["client_id"]]
        if item.get("role") != "student" or not isinstance(item.get("submission_handle"), str):
            raise JoinRoomError("A supplied student notebook did not map to a room submission.")
    return mappings


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--room-url", required=True)
    result.add_argument("--invitation", required=True)
    result.add_argument("--actor", required=True)
    result.add_argument("--base", required=True)
    result.add_argument("--students", required=True, nargs="+")
    result.add_argument("--timeout", type=float, default=30.0)
    return result


def run(arguments: argparse.Namespace) -> dict[str, Any]:
    base_url, room_id, room_url = parse_room_url(arguments.room_url)
    actor = str(arguments.actor).strip()
    invitation = str(arguments.invitation).strip()
    if not actor or not invitation:
        raise JoinRoomError("Invitation and actor must not be empty.")
    if arguments.timeout <= 0:
        raise JoinRoomError("Timeout must be greater than zero.")
    paths, records = notebook_set(arguments.base, arguments.students)
    access = request_access(base_url, room_id, invitation, actor, records, arguments.timeout)
    mappings = validated_mappings(access, records)
    roles = {item["client_id"]: item["role"] for item in mappings}
    return {
        "verified": True,
        "room_url": room_url,
        "actor": actor,
        "notebooks": [{"path": str(path), "role": roles[f"local-{index}"]} for index, path in enumerate(paths)],
    }


def main() -> None:
    try:
        value = run(parser().parse_args())
    except JoinRoomError as error:
        print(f"error: {error}", file=sys.stderr)
        raise SystemExit(2) from error
    print(json.dumps(value, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
