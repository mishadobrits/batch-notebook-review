#!/usr/bin/env python3
"""Render task-range preview notes with the repository's notebook HTML renderer."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


class PreviewError(RuntimeError):
    """An expected task-range preview error."""


def existing_file(path_value: str, label: str) -> Path:
    path = Path(path_value).expanduser().resolve()
    if not path.is_file():
        raise PreviewError(f"{label} does not exist: {path}")
    return path


def default_renderer() -> Path:
    repository = Path(__file__).resolve().parents[4]
    return repository / "project/docs/ipynb-to-html.py"


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--base", required=True, help="base .ipynb notebook")
    result.add_argument("--notes", required=True, help="cell-range notes JSON")
    result.add_argument("--output", required=True, help="preview HTML output")
    result.add_argument("--renderer", default="", help=argparse.SUPPRESS)
    return result


def run(arguments: argparse.Namespace) -> dict[str, object]:
    base = existing_file(arguments.base, "Base notebook")
    notes = existing_file(arguments.notes, "Task-range notes")
    renderer = existing_file(arguments.renderer, "Notebook renderer") if arguments.renderer else default_renderer()
    if not renderer.is_file():
        raise PreviewError(
            "Notebook renderer was not found. Run this skill from the cloned batch-notebook-review repository."
        )
    output = Path(arguments.output).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    command = [
        sys.executable,
        str(renderer),
        str(base),
        "--notes",
        str(notes),
        "--readonly-notes",
        "--title",
        f"Verify task ranges — {base.name}",
        "--source-name",
        base.name,
        "-o",
        str(output),
    ]
    completed = subprocess.run(command, check=False)
    if completed.returncode != 0 or not output.is_file() or output.stat().st_size == 0:
        raise PreviewError("Notebook renderer did not produce the task-range preview HTML.")
    return {
        "written": str(output),
        "bytes": output.stat().st_size,
        "readonly_notes": True,
    }


def main() -> None:
    try:
        result = run(parser().parse_args())
    except (OSError, PreviewError) as error:
        print(f"error: {error}", file=sys.stderr)
        raise SystemExit(2) from error
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
