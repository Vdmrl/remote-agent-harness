# Remote Agent Harness

[Checkpoint 2 presentation (HTML)](docs/presentation-cp2.html)

A custom Python agent harness for remote tool execution in disposable Docker sandboxes. It includes desktop and CLI clients, versioned protocols, session traces and reproducible evaluations. The harness owns model messages, tool decisions, observations and terminal results.

`client → gateway → harness → llm-proxy → model` and `harness → sandbox-manager → Docker sandbox`.
Only the manager sees the Docker socket. Only the gateway publishes a port. See [ADRs](docs/adr/README.md) and [contracts](contracts/README.md).

On Linux, install Docker Engine with Compose v2, Python 3.12+ and uv 0.11.13.

```bash
cp .env.example .env
# Set distinct random RAH_TOKEN and CLIENT_TOKENS values in .env.
docker compose up --build -d --wait
uv sync --locked
set -a; . ./.env; set +a
export RAH_CLIENT_TOKEN="${CLIENT_TOKENS%%,*}"
uv run rah connect
uv run rah ui
```

The default provider is offline mock; no API key is required. Services have real HTTP healthchecks and pinned image/dependency versions. Authentication is mandatory for operations. The default port binds localhost; use a trusted tunnel or terminate TLS before exposing it to another machine.

CLI demonstration (replace SESSION with the ID returned by provision):

```bash
uv run rah provision --fixture baf/tasks/B1.1/fixture
uv run rah send SESSION "Find the service port and write only its number to answer.txt" --wait
uv run rah events SESSION --after 0
uv run rah trace SESSION
uv run rah download SESSION ./artifacts
uv run rah release SESSION
```

The mock lists files and finishes. Use synthetic replay or a live provider to solve the task. A fixture seeds temporary `/work` storage. Download fixture artifacts before release.

### Reproduce checkpoint measurements

Start Compose, export `RAH_CLIENT_TOKEN` with one value from `CLIENT_TOKENS`,
and run from the repository root. Use a fresh output path for each BAF run
since the JSONL runner appends records.

```sh
uv run rah-bench-mount --repeats 10 --output results/mount-bench.json
uv run rah-bench-sandbox --repeats 10 --output results/sandbox-bench.json
```

For mock smoke and full replay, set `LLM_PROVIDER=mock` before starting Compose.
On Linux prepare the shared mount root as in the CI workflow. The CI override
adds a local HTTP fixture for the network policy tests.

```sh
docker compose -f docker-compose.yml -f tests/infra/compose.ci.yml up --build -d --wait
make test-ci
uv run rah-baf --tasks all --repeat 1 --concurrency 4 --replay --output results/chp2-full-replay.jsonl
docker compose -f docker-compose.yml -f tests/infra/compose.ci.yml down -v
```

For the live checkpoint run, set `LLM_PROVIDER=http`, `LLM_PROVIDER_URL` to
your LiteLLM endpoint, `LLM_API_KEY` locally, and
`LLM_MODEL=deepseek-ai/DeepSeek-V4.1-Flash-1017`. Use the base Compose file.

```sh
docker compose -f docker-compose.yml up --build -d --wait
time uv run rah-baf --tasks all --repeat 1 --concurrency 3 --output results/chp2-deepseek-4.1-flash.jsonl --evidence results/chp2-deepseek-4.1-flash-evidence
uv run python -m rah.baf_report results/chp2-deepseek-4.1-flash.jsonl
```

In PowerShell, measure wall time by wrapping the runner in `Measure-Command`.
Reproduce the historical first-checkpoint figures using the revisions,
commands and provider configuration recorded in the first-checkpoint
metadata linked from [the report](docs/report.md).

### Browser client

On the client machine, run `uv run rah ui`. It serves the interface on [http://127.0.0.1:8765](http://127.0.0.1:8765) and opens your browser. Use `uv run rah ui --host 127.0.0.1 --port 8765 --no-browser` to open the page yourself. The startup fields read `RAH_SERVER` and `RAH_CLIENT_TOKEN` when set.

Enter the server URL and the client token, then select **Connect**. With the server's `mount` profile running, enter a local path or use **Browse…**, choose `ro` or `rw`, and select **Mount**. Send a message to see the conversation and live events in separate panes. Expand a tool event to inspect its bounded arguments and output. **Cancel** ends the run. The event stream resumes from its cursor after a drop, and **Reconnect** restarts it manually. **Unmount**, **Disconnect**, and closing the browser tab release the workspace.

The local backend binds only to loopback. Keep it running while you use the browser client. See [client commands](client/README.md) for headless usage.

### Live mounted workspace

Enable the `mount` profile on the server. Set `MOUNT_ROOT` to a dedicated, shared directory in the Linux Docker daemon's filesystem. On a native Linux host where the directory is private, prepare it on the daemon host:

```bash
mount_root=/tmp/rah-workspace-mounts
sudo install -d -m 0755 "$mount_root"
sudo mount --bind "$mount_root" "$mount_root"
sudo mount --make-rshared "$mount_root"
docker compose up --build -d --wait
```

On the tested Docker Desktop WSL2 backend, use the daemon-native default `/tmp/rah-workspace-mounts`. Use a trusted network or TLS for the API that issues mount credentials. For a remote client, set `GATEWAY_BIND` and `MOUNT_SSH_BIND` to reachable addresses and allow the client to reach the API and `MOUNT_SSH_PORT` (default `2222`). Override the SSH hostname with `RAH_MOUNT_SSH_HOST` or `--mount-ssh-host` when it differs from the API hostname.

Run the client on the machine holding the directory:

```bash
export RAH_SERVER=https://gateway.example
uv run rah provision --mount ./workspace --mount-mode rw
uv run rah send SESSION "Update the workspace file" --wait
uv run rah release SESSION
```

Keep the provision process running while the workspace is mounted. Add `--prompt "…"` to run a single prompt headlessly and release on exit. The default `ro` mode also makes the Docker bind read-only. Both modes protect `.git`, `.rah` and `.env` files and reject symlinks and hardlinked files. In `rw`, writes reach the local folder after the writing operation closes.

For live filesystem timings, start the stack with `LLM_PROVIDER=mock` and run `make bench-mount` (or `uv run rah-bench-mount`). Export `RAH_CLIENT_TOKEN` as for the CLI. The benchmark sends a fixed replay to run shell tools in the actual mounted worker. It saves 10 samples per operation, median and p95 in `results/mount-bench.json`. Run `make bench-sandbox` to measure seed sandbox startup, Docker exec and idle RAM.

```bash
make test-ci                         # UI, live Docker and replay smoke on the CI fixture stack
make test-ui                         # browser and headless scenarios against local mocks
make test-docker                     # running mock stack with tests/infra/compose.ci.yml required
uv run rah-baf --replay --tasks all --output results/replay.jsonl
uv run rah-baf --tasks all --repeat 3 --output results/real.jsonl
```

Install the test browser once with `uv run playwright install chromium`. On a Linux machine that needs browser system packages, use `uv run playwright install --with-deps chromium`. The test suites use local mock HTTP and SSH services.

The runner covers fifteen B1–B5 tasks with clean fixtures, hidden checkers, JSONL outcomes and sanitized trace metadata. Replay is synthetic infrastructure evidence. [BAF details](docs/baf.md), [verification report](docs/report.md).

For live inference with an OpenAI-compatible provider, set `LLM_PROVIDER=http`, `LLM_PROVIDER_URL` (a `/v1` base URL or a full chat-completions endpoint), `LLM_API_KEY` and `LLM_MODEL` in `.env`, then recreate `llm-proxy`. The model defaults to `deepseek-4.1-flash`. Use the exact ID served by your provider. See the [HTTP provider configuration](docs/harness.md#openai-compatible-http-provider) for response formats and usage reporting.

```bash
docker compose down -v --remove-orphans
```

Compose shutdown calls manager cleanup. Manager startup reaps labeled orphan sandboxes after an interrupted shutdown. Service state is in memory. Restart invalidates sessions and idempotency history. See [ADR 0004](docs/adr/0004-mounting.md) for workspace transport and cleanup.

The imported layout and upstream revision are recorded in [template-source.md](docs/template-source.md). [Checkpoint status](docs/checkpoint-1.md) and [course roadmap](docs/project-plan.md) distinguish implemented behavior from remaining work.
