#!/usr/bin/env python3
"""Start an isolated local multi-notebook grading-room server.

The server uses a disposable database and an automatically selected port.  It
never kills an unrelated process; this makes the one-chat workflow safe when
another local Criteria or room server is already running.
"""

from __future__ import annotations

import argparse
import signal
import socket
import subprocess
import sys
import tempfile
from pathlib import Path


def free_port(host: str) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind((host, 0))
        return int(probe.getsockname()[1])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0, help="Use 0 to select a free port (the default).")
    args = parser.parse_args()
    port = args.port or free_port(args.host)
    server_script = Path(__file__).with_name("multi_notebook_grader_server.py")
    with tempfile.TemporaryDirectory(prefix="notebook-grading-room-") as temporary:
        database = Path(temporary) / "rooms.sqlite3"
        command = [
            sys.executable,
            str(server_script),
            "--database", str(database),
            "--host", args.host,
            "--port", str(port),
        ]
        process = subprocess.Popen(command)
        try:
            return process.wait()
        except KeyboardInterrupt:
            process.send_signal(signal.SIGTERM)
            try:
                return process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                return process.wait()


if __name__ == "__main__":
    raise SystemExit(main())
