# Security and deployment notes

Batch Notebook Review is designed to run behind an HTTPS reverse proxy. Do not expose the Python `ThreadingHTTPServer` directly to the internet.

## Secrets

- Generate the session-signing secret and deployment-administrator token independently.
- Store them outside the repository in files readable only by the service account.
- Never place room invitations, room-administrator credentials, agent tokens, or deployment credentials in issues, logs, screenshots, or URLs.
- Rotate a room invitation or administrator credential if it is disclosed.

## Public endpoints

Anyone who can reach the service can create a persistent draft room. The application does not implement creation throttling, per-user storage quotas, or automatic room expiry. Operators are responsible for monitoring disk usage and request volume and for adding reverse-proxy controls when needed.

The application accepts request bodies up to 8 MiB. Room setup rejects complete notebook uploads and accepts only exact local-file hashes plus normalized cell IDs, types, and source text. Outputs, execution state, attachments, and metadata must remain on the client.

## Private data

Administrator endpoints can expose student names, notebook names, exact hashes, and stored source cells. Restricted grader and agent endpoints must not expose those fields. Preserve that boundary when changing the API, logs, or error responses.

Do not publish SQLite databases, WAL files, notebooks, exported grading sessions, notes, or deployment configuration containing real paths or credentials.
