# HTTP/JSON and SSE v0

All non-health requests require `Authorization: Bearer TOKEN` and `X-Schema-Version: 0`.
Gateway publishes the client API, and Compose exposes the Mount Manager's SSH listener. Sessions belong to the authenticated owner. Internal HTTP endpoints use a distinct service token.
The two machine-readable entrypoints are `client-server.v0.schema.json` and `harness-sandbox.v0.schema.json`.
Validate an explicit operation definition using `$ref: #/$defs/provision` (or run/exec/collect/result/operation/event as applicable).
Incoming provision/run/exec/collect requests are validated before effects. `v0.schema.json` contains shared legacy envelope definitions; these schema libraries require an explicit definition reference, not validation against an unconstrained root.

Client API: authenticated `GET /v0/connect`; `POST /v0/sessions` with `{files: {relative/path: base64}, request_id: optional-id}`; `POST /v0/sessions/{sid}/runs` with `{request_id,prompt,replay?}`;
`GET .../operations/{request_id}`; `GET .../events?after=cursor` (or Last-Event-ID); `GET .../result`; `GET .../trace`;
`POST .../collect` with `{request_id}`; `POST .../cancel`; `POST .../release`.

Manager API: `POST /v0/sessions` with `{session_id,files}`; `POST .../exec` with `{request_id,tool,args,timeout}`;
`GET .../operations/{request_id}`; `POST .../collect` with `{request_id}`; `POST .../cancel|release`.
Mount provisioning uses `{workspace_mode:"mount",mount_mode:"ro"|"rw",request_id?}` and returns a session ID and mount ticket. The ticket contains the one-use `token`, SSH `host_key` and `port`. After starting reverse SSH, the owning client posts `{sftp_host_key}` to `/v0/sessions/{sid}/attach`. Harness forwards attach to Sandbox Manager, which confirms propagation before allowing runs. Mount workspaces use the original client folder for artifacts. The collect endpoint is available for seed workspaces.
Tools: list; read `{path,encoding: utf-8|cp1251|base64}`; write `{path,content,encoding}`; exec `{command}`.
Paths are relative to /work; fixture input accepts files only, no archives or symlinks.
Limits: 512 files, 64 KiB/file, 2 MiB total, 120 seconds/exec, 120000 output bytes.

Harness session metadata, run results, request IDs and their recorded responses, and sanitized trace events are stored in PostgreSQL by default. Reusing an ID with different arguments returns 409. Sandbox Manager's tool-operation cache belongs to the live worker session.
Clients can opt in to tool previews with `event_details: true` on run. The owner requests the previews with `details=true` on the live SSE endpoint. The server keeps bounded arguments, stdout and stderr for the latest 40 detailed tool events until release. The normal SSE response and exported trace retain their metadata-only format.
Query operation status after transport failure before repeating exec. On Harness restart, interrupted runs are marked failed and orphan workers are removed. Stored results, traces and idempotent responses remain available. The in-memory fallback is used by isolated unit tests without `DATABASE_URL`. See [ADR 0006](../docs/adr/0006-postgres-auth-persistence.md).
Exactly one result event per run. Events replay after the cursor and omit prompts, tool contents and credentials.
Cancellation removes the entire container and descendants. Its tmpfs artifacts are lost; collect before release.
Typed error classes distinguish command, tool, timeout, sandbox, transport, cancellation and model failures.
Model/transport errors may include an optional allowlisted `error.code`; terminal SSE/trace metadata exposes this as `error_code`.
Examples include `provider_http_error`, `provider_transport`, `provider_response_json` and `provider_decision_invalid`.
Codes identify the failing stage without including provider messages, prompts or file content. Unknown codes are omitted.
HTTP validation/auth errors reject the request before an operation is started.
