# Remote Agent Harness

A custom Python agent harness for remote tool execution in disposable Docker sandboxes. It includes desktop and CLI clients, versioned protocols, session traces and reproducible evaluations. The harness owns model messages, tool decisions, observations and terminal results.

`client → gateway → harness → llm-proxy → model` and `harness → sandbox-manager → Docker sandbox`.
Only the manager sees the Docker socket. Only the gateway publishes a port. See [ADRs](docs/adr/README.md) and [contracts](contracts/README.md).

On Linux, install Docker Engine with Compose v2, Python 3.12+, uv 0.11.13, and optionally python3-tk for the desktop client:

```bash
cp .env.example .env
# Set distinct random RAH_TOKEN and CLIENT_TOKENS values in .env.
docker compose up --build -d --wait
uv sync --locked
set -a; . ./.env; set +a
export RAH_CLIENT_TOKEN="${CLIENT_TOKENS%%,*}"
uv run rah connect
uv run rah gui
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

The mock lists files and finishes. Use synthetic replay or a live provider to solve the task. The GUI supports authenticated connection, fixture upload, sending, event display, cancellation and artifact download. A fixture seeds temporary `/work` storage. Download fixture artifacts before release.

### Live mounted workspace

Enable the `mount` profile on the server. Set `MOUNT_ROOT` to a dedicated, shared directory in the Linux Docker daemon's filesystem. On a native Linux host where the directory is private, prepare it on the daemon host:

```bash
mount_root=/tmp/rah-workspace-mounts
sudo install -d -m 0755 "$mount_root"
sudo mount --bind "$mount_root" "$mount_root"
sudo mount --make-rshared "$mount_root"
docker compose --profile mount up --build -d --wait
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

For live tools and filesystem timings, start the stack with `LLM_PROVIDER=mock` and run `uv run pytest -m docker` followed by `make bench-mount` (or `uv run rah-bench-mount`). Export `RAH_CLIENT_TOKEN` as for the CLI. The benchmark sends a fixed replay to run shell tools in the actual mounted worker. It saves 10 samples per operation, median and p95 in `results/mount-bench.json`.

```bash
make test-ci                         # offline; no Docker/model/network
make test-docker                     # opt-in; running default-mock stack required
uv run rah-baf --replay --tasks all --output results/replay.jsonl
uv run rah-baf --tasks all --repeat 3 --output results/real.jsonl
```

The runner covers fifteen B1–B5 tasks with clean fixtures, hidden checkers, JSONL outcomes and sanitized trace metadata. Replay is explicitly synthetic infrastructure evidence. It does not measure model quality. [BAF details](docs/baf.md), [verification report](docs/report.md).

For live inference with an OpenAI-compatible provider, set `LLM_PROVIDER=http`, `LLM_PROVIDER_URL` (a `/v1` base URL or a full chat-completions endpoint), `LLM_API_KEY` and `LLM_MODEL` in `.env`, then recreate `llm-proxy`. The model defaults to `deepseek-4.1-flash`. Use the exact ID served by your provider. See the [HTTP provider configuration](docs/harness.md#openai-compatible-http-provider) for response formats and usage reporting.

```bash
docker compose down -v --remove-orphans
```

Compose shutdown calls manager cleanup. Manager startup reaps labeled orphan sandboxes after an interrupted shutdown. Service state is in memory. Restart invalidates sessions and idempotency history. See [ADR 0004](docs/adr/0004-mounting.md) for workspace transport and cleanup.

The imported layout and upstream revision are recorded in [template-source.md](docs/template-source.md). [Checkpoint status](docs/checkpoint-1.md) and [course roadmap](docs/project-plan.md) distinguish implemented behavior from remaining work.
