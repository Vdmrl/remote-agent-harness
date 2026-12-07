# Browser and command-line clients

Install with `uv sync --locked` on the machine holding the local workspace. Set `RAH_CLIENT_TOKEN` and optionally `RAH_SERVER` (default `http://localhost:8080`).

## Browser

```bash
uv run rah ui
# Or open http://127.0.0.1:8765 manually after starting:
uv run rah ui --host 127.0.0.1 --port 8765 --no-browser
```

1. Enter the server URL and client token, then select **Connect**.
2. With the Compose stack running and its SSH port reachable from the client, use **Browse…** or type a local directory. Select `ro` or `rw`, then **Mount**. The tunnel indicator shows the active mode.
3. Send a message. The conversation shows the agent's final reply. The live event pane shows the run, tool arguments, exit code and expandable output. **Cancel** ends the run. **Reconnect** resumes after the last event ID.
4. **Unmount** releases the workspace. **Disconnect** or closing the tab releases the session and tunnel.

The UI backend runs locally and maintains one session. If the browser stops responding, the backend releases the session after about two minutes. Configure remote API and SSH addresses as described in the [project README](../README.md).

## Headless CLI

First check the authenticated connection and start the tunnel in terminal 1.

```bash
uv run rah connect
uv run rah provision --mount ./workspace --mount-mode rw
```

The mount command prints the session ID. Keep it running while using that ID in terminal 2.

```bash
uv run rah send SESSION "Inspect the workspace"
uv run rah events SESSION --after 0
uv run rah status SESSION REQUEST_ID
uv run rah cancel SESSION
uv run rah release SESSION
```

Use `--mount-mode ro` for read-only access. To mount, run one prompt and release in the same process, use `uv run rah provision --mount ./workspace --mount-mode ro --prompt "Inspect the workspace"`. For fixture workflows, `provision --fixture ./fixture` seeds temporary files and `download SESSION ./artifacts` collects them.

## Tests

```bash
uv run playwright install chromium
make test-ui
make test-ci
```

The Playwright and CLI tests use local mock HTTP and Reverse SSH services. Ubuntu CI installs Chromium with `uv run playwright install --with-deps chromium`. Install dependencies and the browser before running the offline suites.
