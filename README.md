# Remote Agent Harness

[Checkpoint 3 report](docs/report.md) · [ADRs](docs/adr/) · [BAF catalogue](docs/baf.md) · [Harness guide](docs/harness.md) · [Raw results](results/) · [Checkpoint 2 presentation](docs/presentation-cp2.html)

[Sample traces](results/sample-traces/) · [B5.1 success](results/sample-traces/b5.1-baseline-success.trace.json) · [B1.2 early failure](results/sample-traces/b1.2-baseline-early-fail.trace.json) · [B3.4 verification and repair failure](results/sample-traces/b3.4-structured-verify-repair-fail.trace.json)

A Python agent harness for remote tool execution in disposable Docker sandboxes. It includes browser and CLI clients, versioned protocols, session traces and reproducible evaluations. The harness owns model messages, tool decisions, observations and terminal results.

`client → gateway → harness → llm-proxy → model` and `harness → sandbox-manager → Docker sandbox`.
Only sandbox-manager sees the Docker socket. Gateway publishes HTTP and mount-manager publishes SSH. PostgreSQL stores accounts, sessions and traces on the internal service network. See [ADRs](docs/adr/README.md) and [contracts](contracts/README.md).

Start at [gateway login](src/rah/gateway.py#L58) for account authentication and [session loading](src/rah/db.py#L202) for persisted history.

On Linux, install Docker Engine with Compose v2, Python 3.12+ and uv 0.11.13.

```bash
cp .env.example .env
# Set distinct random RAH_TOKEN, CLIENT_TOKENS and POSTGRES_PASSWORD values in .env.
set -a; . ./.env; set +a
```

On a native Linux Docker host, prepare `MOUNT_ROOT` as a shared bind mount before starting Compose. Skip this step on Docker Desktop with the WSL2 backend.

```bash
sudo install -d -m 0755 "$MOUNT_ROOT"
sudo mount --bind "$MOUNT_ROOT" "$MOUNT_ROOT"
sudo mount --make-rshared "$MOUNT_ROOT"
```

```bash
docker compose up --build -d --wait
uv sync --locked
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

For infrastructure measurements, start Compose with `LLM_PROVIDER=mock`.
Export `RAH_CLIENT_TOKEN` with one value from `CLIENT_TOKENS` and run from the
repository root. Use a fresh output path for each BAF run since the JSONL
runner appends records.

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
make baf-smoke
uv run python scripts/cp3_mount_demo.py
uv run rah-baf --tasks all --repeat 1 --concurrency 4 --replay --output results/chp2-full-replay.jsonl
docker compose -f docker-compose.yml -f tests/infra/compose.ci.yml down -v
```

For the live Checkpoint 3 runs, set `LLM_PROVIDER=http`, `LLM_PROVIDER_URL` to
your LiteLLM endpoint, `LLM_API_KEY` locally, and
`LLM_MODEL=deepseek-ai/DeepSeek-V4.1-Flash-1017`. Use the base Compose file.

```sh
docker compose -f docker-compose.yml up --build -d --wait
uv run rah-baf --tasks B1.1,B5.1,B9.3,C1,C4 --concurrency 1 --output results/rerun-cp3-smoke.jsonl --evidence results/rerun-cp3-smoke-evidence
time uv run rah-baf --tasks all --repeat 3 --concurrency 2 --harness rah-baseline --output results/rerun-baseline-v41.jsonl --evidence results/rerun-baseline-v41-evidence
time uv run rah-baf --tasks all --repeat 3 --concurrency 2 --harness rah-structured --output results/rerun-structured-v41.jsonl --evidence results/rerun-structured-v41-evidence
time uv run rah-baf --tasks all --repeat 3 --concurrency 2 --harness langgraph-react --output results/rerun-langgraph-v41.jsonl --evidence results/rerun-langgraph-v41-evidence
LLM_MODEL=deepseek-ai/DeepSeek-V4-Flash-0731 docker compose up -d --no-deps --wait llm-proxy
time uv run rah-baf --tasks all --repeat 3 --concurrency 2 --harness rah-baseline --output results/rerun-best-own-v4.jsonl --evidence results/rerun-best-own-v4-evidence
make report-cp3
```

For the fourth run we chose the stronger in-house variant by total passes, then elapsed time and total tokens. That was `rah-baseline`. In PowerShell, measure wall time with `Measure-Command`. `make report-cp3` reads the published JSONL and sidecar metadata. Pass your new files explicitly to `uv run python -X utf8 -m rah.baf_report --cp3` to analyze a rerun with matching metadata.
Reproduce the historical first-checkpoint figures using the revisions,
commands and provider configuration recorded in the first-checkpoint
metadata linked from [the report](docs/report.md).

### Browser client

On the client machine, run `uv run rah ui`. It serves the interface on [http://127.0.0.1:8765](http://127.0.0.1:8765) and opens your browser. Use `uv run rah ui --host 127.0.0.1 --port 8765 --no-browser` to open the page yourself. The startup fields read `RAH_SERVER` and `RAH_CLIENT_TOKEN` when set.

Enter the server URL and register or sign in with a username and password. The Bearer tab also accepts a preissued client token. Enter a local path or use **Browse…**, choose `ro` or `rw`, and select **Mount**. Send a message to see live events, expand a tool event to inspect its output and use **Cancel** to end a run. Automatic and manual reconnect resume from the last event. **Unmount**, **Disconnect**, and closing the browser tab release the workspace.

The local backend binds only to loopback. Keep it running while you use the browser client. See [client commands](client/README.md) for headless usage.

### Live mounted workspace

Set `MOUNT_ROOT` to a dedicated, shared directory in the Linux Docker daemon's filesystem. On a Linux VM, prepare it on the daemon host:

```bash
mount_root=/tmp/rah-workspace-mounts
sudo install -d -m 0755 "$mount_root"
sudo mount --bind "$mount_root" "$mount_root"
sudo mount --make-rshared "$mount_root"
docker compose up --build -d --wait
```

On the tested Docker Desktop WSL2 backend, use the daemon-native default `/tmp/rah-workspace-mounts`. Use a trusted network or TLS for the API that issues mount credentials. For a remote client, set `GATEWAY_BIND` and `MOUNT_SSH_BIND` to reachable addresses and allow the client to reach the API and `MOUNT_SSH_PORT` (default `2222`). Override the SSH hostname with `RAH_MOUNT_SSH_HOST` or `--mount-ssh-host` when it differs from the API hostname.

On the other machine, run `uv run rah ui`, enter the VM's HTTPS Gateway URL, sign in, and mount a folder from that machine. For a headless client, `uv run rah register USER` and `uv run rah login USER` prompt for the password. Set the issued token in `RAH_CLIENT_TOKEN` before provisioning:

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

The runner covers 39 tasks across B1–B9 and C1–C4 with clean fixtures, hidden checkers, JSONL outcomes and sanitized trace metadata. Replay is synthetic infrastructure evidence. [BAF details](docs/baf.md), [verification report](docs/report.md).

For live inference with an OpenAI-compatible provider, set `LLM_PROVIDER=http`, `LLM_PROVIDER_URL` (a `/v1` base URL or a full chat-completions endpoint), `LLM_API_KEY` and `LLM_MODEL` in `.env`, then recreate `llm-proxy`. The model defaults to `deepseek-4.1-flash`. Use the exact ID served by your provider. See the [HTTP provider configuration](docs/harness.md#openai-compatible-http-provider) for response formats and usage reporting.

```bash
docker compose down -v --remove-orphans
```

Compose shutdown calls manager cleanup. Startup reaps labeled orphan sandboxes after an interrupted shutdown. PostgreSQL retains session metadata, idempotency responses and traces through a service restart. `down -v` removes the database volume. See [ADR 0004](docs/adr/0004-mounting.md) and [ADR 0006](docs/adr/0006-postgres-auth-persistence.md).

The imported layout and upstream revision are recorded in [template-source.md](docs/template-source.md). [Checkpoint status](docs/checkpoint-1.md) and [course roadmap](docs/project-plan.md) distinguish implemented behavior from remaining work.
