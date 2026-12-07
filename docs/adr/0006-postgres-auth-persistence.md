# 0006 — PostgreSQL, accounts and session persistence

Status: Accepted, 2026-12-04.

This decision supersedes the in-memory session storage and static-token-only
authentication in [ADR 0003](0003-protocols-sessions.md). Both transport
decisions remain Accepted. Client ↔ server uses HTTP/JSON and SSE with event
cursors. Harness ↔ Sandbox Manager uses HTTP/JSON v0 with explicit request
IDs. Both HTTP interfaces retain the `X-Schema-Version: 0` header.

Gateway issues and revokes eight-hour bearer tokens. Passwords are salted
with 16 random bytes and hashed using PBKDF2-HMAC-SHA256 with 600,000
iterations. Only the bearer token's SHA-256 digest is stored. The
database identity stays the same across logins. Existing static CI and
headless tokens retain their hashed identity. Service calls still use
the internal bearer credential and the owner header set by Gateway.

PostgreSQL stores users, tokens, session metadata, operation request
hashes and responses, ordered trace events and terminal results. The
database serializes slot reservations and enforces the 128 active-session
limit. Harness keeps a process-local cache for live sessions and SSE.
A live Worker remains tied to one Harness process. On startup, Harness
asks Sandbox Manager to reap old workers, marks interrupted operations
failed and releases their slots. Historical traces and results remain
readable. A matching request ID returns the stored result. A reused ID
with different input is rejected. Mount tickets, prompts, fixtures and
live tool previews stay out of PostgreSQL.

Compose starts PostgreSQL 16.8 Alpine with a named volume and an internal
endpoint. Set a distinct `POSTGRES_PASSWORD` in the local environment.
For older local setups, the Compose default uses the configured service
token as the database password. Run the services on a trusted host and
use TLS or a trusted tunnel across machines. The volume contains user
and run data and needs the same access controls and retention policy as
the deployment. `docker compose down -v` removes it.

| Choice | Consequence |
|---|---|
| PostgreSQL | Gateway and Harness can share transactional storage without a shared filesystem. Adds a service, startup dependency and backup responsibility. |
| SQLite | Convenient for a single process or host volume. Requires coordinating a shared file across independent services and managing writer contention. |
| In-memory | Fast, suitable for isolated offline tests. Service restart loses authorization state and operation history. |

This deployment runs one Harness replica. Worker ownership, task progress
and ephemeral mount state would need explicit coordination before scaling
Harness horizontally. A database outage can interrupt a request, so
clients should query or retry with the same request ID instead of starting
another command with a fresh ID.
