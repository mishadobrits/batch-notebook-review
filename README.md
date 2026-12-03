# Batch Notebook Review

Batch Notebook Review is a browser-based workspace for reviewing many Jupyter notebooks against one base notebook. The optional Python server adds persistent rooms, concurrent graders, restricted agent access, versioned notes and grades, and private room administration.

The server uses only the Python standard library and SQLite. The browser interface is self-contained under `project/docs/`.

## What the server retains

- room names, status, timestamps, and credential digests;
- student and notebook names in administrator-only views;
- SHA-256 hashes of the exact uploaded notebook bytes;
- code and Markdown cell source with deterministic cell IDs;
- task definitions, notes, grades, versions, and append-only audit history.

It does not retain complete notebook files, notebook outputs, execution counts, or notebook metadata. Raw uploads are parsed and discarded after their hashes and source cells are stored.

Graders must provide both the room invitation and the exact complete set of local notebook hashes. Successful grader and agent responses use opaque submission handles and do not expose stored names, hashes, or source.

## Requirements

- Python 3.10 or newer;
- a modern browser;
- an HTTPS reverse proxy for production use.

No third-party Python packages are required.

## Run locally

From the repository root:

```bash
mkdir -p .local
python3 project/private-code/multi_notebook_grader_server.py \
  --database .local/rooms.sqlite3 \
  --host 127.0.0.1 \
  --port 4174
```

Open <http://127.0.0.1:4174/rooms/>. Local mode generates a temporary session-signing secret and does not enable deployment-wide administration. Room-administrator credentials still work.

Run the server tests with:

```bash
python3 -m unittest discover \
  -s project/private-code \
  -p 'test_multi_notebook_grader_server.py'
```

## Production deployment

The example systemd unit is [`project/private-code/multi-notebook-rooms.service.example`](project/private-code/multi-notebook-rooms.service.example). Before enabling it:

1. create a dedicated unprivileged service account;
2. place the repository under `/opt/batch-notebook-review`;
3. create `/var/lib/batch-notebook-review` for the SQLite database;
4. create independent, random session and deployment-administrator secrets of at least 32 characters under `/etc/batch-notebook-review`;
5. keep the Python service bound to localhost and expose it only through a hardened HTTPS reverse proxy;
6. verify that secret values never appear in service logs or repository files.

Use `--secure-cookies` whenever the public endpoint is HTTPS. Back up the SQLite database together with its WAL state using SQLite-aware tooling.

The public room-creation endpoint intentionally has no built-in throttling, quota, or automatic expiry. The fixed HTTP request boundary is 128 MB. Operators exposing the service publicly should add monitoring and, where appropriate, reverse-proxy rate or body-size controls.

## Documentation

- [Room API and privacy boundary](project/docs/MULTI_NOTEBOOK_ROOMS_API.md)
- [Restricted API guide for agents](AGENT_API.md)
- [Standalone grader guide](project/docs/MULTI_NOTEBOOK_GRADER_GUIDE.md)

The historical `multi-notebook-*` filenames and browser storage keys remain unchanged for compatibility with existing exports and deployments.

## Repository contents

- `project/private-code/multi_notebook_grader_server.py` — room server and SQLite storage;
- `project/private-code/test_multi_notebook_grader_server.py` — dependency-free server tests;
- `project/private-code/multi-notebook-rooms.service.example` — hardened systemd example;
- `project/docs/` — browser application, renderer, and vendored browser dependencies.

Third-party notices are retained next to their vendored assets, including KaTeX, jsdiff, and the LaTeX diff bundle.
