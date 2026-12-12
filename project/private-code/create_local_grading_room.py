#!/usr/bin/env python3
"""Create and finalize a local multi-notebook room after range confirmation."""

from __future__ import annotations

import argparse
import base64
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote, urlencode, urljoin, urlparse, urlunparse


def json_request(url: str, *, method: str = "GET", value: object | None = None, token: str | None = None) -> dict:
    body = None if value is None else json.dumps(value, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=body, method=method)
    request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise SystemExit(f"Room API returned HTTP {error.code}: {detail}") from error
    except urllib.error.URLError as error:
        raise SystemExit(f"Could not reach the room server: {error.reason}") from error


def clean_base_url(value: str) -> str:
    parsed = urlparse(value.rstrip("/"))
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise SystemExit("--server-url must be an HTTP(S) URL")
    return urlunparse((parsed.scheme, parsed.netloc, "", "", "", "")).rstrip("/")


def encoded_file(path: Path) -> str:
    try:
        return base64.b64encode(path.read_bytes()).decode("ascii")
    except OSError as error:
        raise SystemExit(f"Could not read {path}: {error}") from error


def read_json(path: Path, label: str):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as error:
        raise SystemExit(f"{label} is not valid JSON: {error}") from error


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server-url", required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--student", action="append", required=True)
    parser.add_argument("--task-ranges", required=True)
    parser.add_argument("--room-name", required=True)
    parser.add_argument("--reviewer", required=True)
    args = parser.parse_args()

    base = Path(args.base).expanduser().resolve()
    students = [Path(value).expanduser().resolve() for value in args.student]
    task_path = Path(args.task_ranges).expanduser().resolve()
    for path, label in [(base, "Base notebook"), *[(path, "Student notebook") for path in students]]:
        if not path.is_file():
            raise SystemExit(f"{label} does not exist: {path}")
    tasks = read_json(task_path, "Task ranges")
    if not isinstance(tasks, list) or not tasks:
        raise SystemExit("The confirmed task-ranges file must be a non-empty array.")

    origin = clean_base_url(args.server_url)
    created = json_request(urljoin(origin + "/", "api/v1/rooms"), method="POST", value={"name": args.room_name})
    room_id = created["id"]
    admin_token = created["admin_token"]
    manifest = {
        "actor": args.reviewer,
        "base": {"notebook_name": base.name, "content_base64": encoded_file(base)},
        "students": [
            {
                "student_name": path.stem,
                "notebook_name": path.name,
                "content_base64": encoded_file(path),
                "notes": [],
            }
            for path in students
        ],
        "tasks": tasks,
    }
    json_request(
        urljoin(origin + "/", f"api/v1/rooms/{room_id}/admin/manifest"),
        method="PUT", value=manifest, token=admin_token,
    )
    finalized = json_request(
        urljoin(origin + "/", f"api/v1/rooms/{room_id}/finalize"),
        method="POST", value={"actor": args.reviewer}, token=admin_token,
    )
    invitation = finalized["invitation"]
    room_path = f"/rooms/{room_id}"
    prepared = origin + room_path + "?" + urlencode({"name": args.reviewer, "invitation": invitation})
    print(json.dumps({
        "status": "active",
        "room_id": room_id,
        "room_url": origin + room_path,
        "prepared_url": prepared,
        "invitation": invitation,
        "reviewer": args.reviewer,
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
