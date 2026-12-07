# Harness implementation

## Checkpoint 3 variants

Select the server default with `HARNESS_IMPL`. A provision request can
override it with `harness`, and `rah-baf --harness` does so for each
attempt. The variant is fixed for the session and recorded in the result.
All variants use the decision and tool adapters in
[`agent_loop`](../src/rah/harness.py#L215). Each model request goes through
`/v0/decision` on LLM Proxy. Each tool action goes through
`/v0/sessions/{sid}/exec` on Sandbox Manager. Trace ordering, request
IDs, token accounting and timeout/cancellation handling are shared.

| Variant | Context, control and recovery |
|---|---|
| `rah-baseline` | Python model/tool loop with full tool observations. Ordinary tool errors are visible to the model. |
| `rah-structured` | Python loop with head/tail compaction after 6,000 characters for large read and command output, at most two targeted repair hints for invalid arguments or tool errors, and one verification prompt after writes or commands when steps remain. Replay leaves recorded decisions untouched. |
| `langgraph-react` | LangGraph StateGraph schedules separate model and tool nodes with conditional edges for completion and errors. The model sees each tool observation before choosing its next action and receives an extra instruction to match the requested output format. |

[`agent_variants.py`](../src/rah/agent_variants.py#L73) contains the policies
and graph. LangGraph is pinned to 1.2.25, supports Python 3.12 and is
licensed under MIT. This integration uses the StateGraph runtime
with the project's protocol adapters. [Source](https://github.com/langchain-ai/langgraph) ·
[Pinned release](https://pypi.org/project/langgraph/1.2.25/)

`src/rah/harness.py::agent_loop` owns the loop. It supplies the system tool descriptions and user prompt, requests exactly one structured decision through llm-proxy, validates JSON and tool arguments, invokes sandbox-manager, appends the actual observation and repeats. A final decision or bounded failure emits one terminal result. Limits are 40 decisions, 300 seconds between decisions, 30 seconds per tool and 120 seconds per provider request; a blocking inference can extend the overall wall time beyond 300 seconds. Cancellation closes the sandbox independently of inference and suppresses late model results.

`sandbox.py` creates one nonroot, network-disabled container per session. The seed workspace uses a 16 MiB tmpfs at `/work`. The mount workspace uses a propagated SSHFS bind at the same path. Both modes have an 8 MiB tmpfs at `/tmp`, a read-only root, all capabilities dropped, no-new-privileges, 256 MiB RAM without swap, one CPU and 64 PIDs. Only `worker.py` and package initialization enter the tool image. Fixture input is a bounded path-to-base64 mapping. Tools validate relative paths and resolved symlinks. Read/write support text codecs and base64, preserving binary and CRLF fixtures. Collected fixture symlinks and special files are rejected.

The manager's operation map deduplicates request IDs and rejects argument conflicts. Exec is never automatically retried. A transport failure requires querying the operation status before deciding what to do next. Timeout removes the whole sandbox, including descendants. A command's nonzero exit becomes an observation with typed error, allowing the agent to inspect stderr and recover. Session cancellation is terminal. The harness allows up to 128 unreleased sessions. Release frees a slot, and PostgreSQL retains the session record for status, trace and request deduplication across restarts. Startup removes this project's labeled orphan containers and marks interrupted runs failed.

`gateway.py` authenticates Bearer tokens. Account tokens resolve to a database user ID. Legacy static tokens use a stable derived owner ID. The gateway sets the internal credentials and ownership header. Internal HTTP endpoints require service authentication. Compose publishes the Gateway API and the Mount Manager SSH entry point. Use TLS or a trusted tunnel for remote API access.

`GET .../events` returns SSE with monotonic IDs and cursor replay. Streams close after completion or 30 seconds, so reconnect with the last cursor for longer runs. `GET .../trace` retrieves the sanitized metadata stored in PostgreSQL, including tool names, exit codes, error classes, usage, model, provider and timing. Prompts, file contents, command arguments, auth headers and provider credentials are omitted from persisted trace events. Terminal answers are persisted and returned to their owner. The BAF runner saves task artifacts and detailed local evidence under ignored `results/`.

`client.py` implements bounded HTTP calls shared by the CLI and `webui.py`. The browser talks to a loopback server, which holds the client connection and the Reverse SFTP tunnel. `protocol.py` defines the decision format, and `contracts/` describes both wire boundaries. The host-side BAF checker compares collected artifacts.

## OpenAI-compatible HTTP provider

Compose defaults to `mock` for offline runs and replay. For live inference, set `LLM_PROVIDER=http` in the local `.env` and configure `LLM_API_KEY`, `LLM_MODEL` (the endpoint's model ID), and `LLM_PROVIDER_URL`. The default model ID is `deepseek-4.1-flash`. A URL ending in `/v1` or `/v1/` is expanded to `/v1/chat/completions`. A full endpoint URL is used as configured. Recreate `llm-proxy` after updating the environment.

`LLM_RESPONSE_FORMAT` defaults to `json_schema`. HTTP 400 in that mode triggers one retry with `json_object`. Set `json_object` to request it directly, or `none` to omit the API field. Plain JSON and a response wrapped in a Markdown code fence are accepted, then validated against the same decision protocol. The HTTP provider rejects replay.

[`provider_decision`](../src/rah/llm_proxy.py#L45) forwards provider usage. The harness sums numeric counters across successful model decisions and includes them in the terminal trace event and the BAF JSONL record. Typed diagnostic codes identify HTTP status, transport, JSON parsing and decision failures without including raw provider errors.

Follow a run from [decision validation](../src/rah/protocol.py#L26) to [the tool endpoint](../src/rah/sandbox.py#L341) and [Worker dispatch](../src/rah/worker.py#L69). For mounted workspaces, see the [client tunnel](../src/rah/mount_client.py#L157) and [SSHFS attachment](../src/rah/mount_manager.py#L186).
