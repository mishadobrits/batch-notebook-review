#!/usr/bin/env python3
"""Inspect normalized notebook cells and validate Batch Notebook Review task ranges."""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any


class TaskRangeError(ValueError):
    """An expected task-range validation error."""


def source_text(cell: dict[str, Any]) -> str:
    source = cell.get("source", "")
    if isinstance(source, list) and all(isinstance(item, str) for item in source):
        return "".join(source)
    if isinstance(source, str):
        return source
    raise TaskRangeError("Notebook cell source must be a string or an array of strings.")


def fnv1a(value: str) -> str:
    result = 0x811C9DC5
    encoded = value.encode("utf-16-le", "surrogatepass")
    for offset in range(0, len(encoded), 2):
        result ^= encoded[offset] | (encoded[offset + 1] << 8)
        result = (result * 0x01000193) & 0xFFFFFFFF
    return f"{result:08x}"


def load_notebook(path_value: str) -> dict[str, Any]:
    path = Path(path_value).expanduser().resolve()
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise TaskRangeError(f"Could not read a valid UTF-8 notebook: {path}") from error
    if not isinstance(value, dict) or not isinstance(value.get("cells"), list):
        raise TaskRangeError(f"Not a Jupyter notebook: {path}")
    return value


def normalized_cells(notebook: dict[str, Any]) -> list[dict[str, Any]]:
    cells = notebook["cells"]
    reserved = {
        str(cell.get("id", "")).strip()
        for cell in cells
        if isinstance(cell, dict) and str(cell.get("id", "")).strip()
    }
    seen: set[str] = set()
    result = []
    for index, cell in enumerate(cells):
        if not isinstance(cell, dict):
            raise TaskRangeError(f"Notebook cell {index + 1} is not an object.")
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
        result.append({
            "index": index,
            "id": cell_id,
            "cell_type": cell_type,
            "first_line": source.splitlines()[0].strip() if source.splitlines() else "",
        })
    return result


def load_tasks(path_value: str) -> list[dict[str, Any]]:
    path = Path(path_value).expanduser().resolve()
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise TaskRangeError(f"Could not read valid task-range JSON: {path}") from error
    if not isinstance(value, list) or not value:
        raise TaskRangeError("Task ranges must be a non-empty JSON array.")
    return value


def validate_tasks(cells: list[dict[str, Any]], tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    indexes = {cell["id"]: cell["index"] for cell in cells}
    previous_end = -1
    clean = []
    for index, task in enumerate(tasks):
        label = f"tasks[{index}]"
        if not isinstance(task, dict):
            raise TaskRangeError(f"{label} must be an object.")
        required = {"start_cell_id", "end_cell_id", "points"}
        missing = sorted(required - set(task))
        if missing:
            raise TaskRangeError(f"{label} is missing: {', '.join(missing)}.")
        unsupported = sorted(set(task) & {"cell_id", "end_before_cell_id"})
        if unsupported:
            raise TaskRangeError(f"{label} uses unsupported legacy fields: {', '.join(unsupported)}.")
        start = task["start_cell_id"]
        end = task["end_cell_id"]
        if not isinstance(start, str) or not start.strip() or start not in indexes:
            raise TaskRangeError(f"{label}.start_cell_id does not identify a normalized base cell.")
        if not isinstance(end, str) or not end.strip() or end not in indexes:
            raise TaskRangeError(f"{label}.end_cell_id does not identify a normalized base cell.")
        points = task["points"]
        if isinstance(points, bool) or not isinstance(points, (int, float)) or not math.isfinite(points) or points < 0:
            raise TaskRangeError(f"{label}.points must be a finite non-negative number.")
        start_index = indexes[start]
        end_index = indexes[end]
        if end_index < start_index:
            raise TaskRangeError(f"{label}.end_cell_id precedes its start cell.")
        if start_index <= previous_end:
            raise TaskRangeError("Task ranges must be ordered and non-overlapping.")
        previous_end = end_index
        clean.append({"start_cell_id": start, "end_cell_id": end, "points": points})
    return clean


def task_notes(cells: list[dict[str, Any]], tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert validated task ranges into readonly cell-range preview notes."""
    clean = validate_tasks(cells, tasks)
    by_id = {cell["id"]: cell for cell in cells}
    colors = ("#3584e4", "#9141ac", "#26a269", "#c64600", "#a51d2d", "#1c71d8")
    result = []
    for index, task in enumerate(clean, 1):
        start = by_id[task["start_cell_id"]]
        end = by_id[task["end_cell_id"]]
        heading = str(start.get("first_line", "")).lstrip("# ").strip()
        title = f"Task range {index}"
        if heading:
            title += f": {heading}"
        result.append({
            "runtime_note_id": f"task-range-preview-{index}",
            "color": colors[(index - 1) % len(colors)],
            "opacity": 0.65,
            "header": title,
            "comment": (
                f"Proposed maximum: {task['points']} points. "
                f"Inclusive notebook cells {start['index'] + 1}–{end['index'] + 1}."
            ),
            "anchors": [{
                "target": "cell_range",
                "start_cell_id": task["start_cell_id"],
                "end_cell_id": task["end_cell_id"],
            }],
        })
    return result


def write_notes(path_value: str, notes: list[dict[str, Any]]) -> Path:
    path = Path(path_value).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.write_text(json.dumps(notes, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError as error:
        raise TaskRangeError(f"Could not write task-range notes: {path}") from error
    return path


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    commands = result.add_subparsers(dest="command", required=True)
    inspect = commands.add_parser("inspect", help="print normalized base-notebook cells as JSON")
    inspect.add_argument("--base", required=True)
    validate = commands.add_parser("validate", help="validate task ranges against a base notebook")
    validate.add_argument("--base", required=True)
    validate.add_argument("--tasks", required=True)
    notes = commands.add_parser("notes", help="convert task ranges to readonly cell-range notes")
    notes.add_argument("--base", required=True)
    notes.add_argument("--tasks", required=True)
    notes.add_argument("--output", required=True)
    return result


def run(arguments: argparse.Namespace) -> dict[str, Any] | list[dict[str, Any]]:
    cells = normalized_cells(load_notebook(arguments.base))
    if arguments.command == "inspect":
        return cells
    tasks = validate_tasks(cells, load_tasks(arguments.tasks))
    if arguments.command == "notes":
        output = write_notes(arguments.output, task_notes(cells, tasks))
        return {"written": str(output), "note_count": len(tasks)}
    return {"valid": True, "task_count": len(tasks), "total_points": sum(item["points"] for item in tasks)}


def main() -> None:
    try:
        value = run(parser().parse_args())
    except TaskRangeError as error:
        print(f"error: {error}", file=sys.stderr)
        raise SystemExit(2) from error
    print(json.dumps(value, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
