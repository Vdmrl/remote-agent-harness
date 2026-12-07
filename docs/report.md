# Checkpoint-one verification report

Development environment: Windows host, Docker Desktop Linux Engine (`desktop-linux`), Python 3.13.13 locally and pinned Python 3.12.12 in containers. Date: 2026-11-05. Linux-clone instructions are provided; the development run is not a fresh external Linux-clone demonstration.

Executed verification:

| Check | Observed result |
|---|---|
| `uv sync --locked` | passed |
| `uv run --locked pytest -q` | 33 passed, 3 opt-in Docker cases deselected |
| independent committed clone, Linux Python 3.12 container | revision `9a83c3a3a217a5b71c3f21bcb54cb0a7739d946b`: 18 passed, 3 Docker deselected; tests/fixtures mounted read-only |
| `docker --context desktop-linux compose config --quiet` | passed |
| `docker --context desktop-linux compose up --build -d --wait` | all four long-running services healthy; sandbox-image build job exited successfully |
| `uv run pytest -m docker -q` | 3 passed: isolation/tools/idempotency, cancel with descendants, timeout removal |
| live client handshake | correct token connected; wrong token 401; unsupported schema version 400 |
| `uv run rah-baf --replay --tasks all --output results/replay-final.jsonl` | 15/15 passed; provider mock, model offline-replay, synthetic true; sum of task durations 83.658 seconds |
| graceful `docker compose down -v --remove-orphans` | removed an active session sandbox; zero project-labeled containers remained |
| configured-secret scan | no configured internal/client/bridge tokens in tracked files or 29 saved trace metadata files |
| committed binary fixture | B4.3 Git blob equals working file, cp1251 and three CRLF lines preserved; `.gitattributes` disables fixture conversion |
| local Codex bridge HTTP structured greeting | parent workflow verified actual gpt-6-luna inference, synthetic:false and returned usage |
| native Tk launch | one window titled Remote Agent Harness appeared; no session created; screenshot capture unavailable |

The offline suite exercises auth/version rejection, explicit operation schema validation, traversal and symlink rejection, binary/cp1251 data, operation deduplication, session ownership, event cursor replay, exactly-one-result cancellation races, structured bridge parsing, protected client connect, artifact download safety and all fifteen B1–B5 synthetic checker cases including negative mutations. It runs no model calls and no task commands on the host. FastAPI lifecycle and upstream Starlette compatibility emit deprecation warnings; no check failure is hidden by them.

The final suite includes regressions for a lost provision response, retry after a failed fixture seed, SSE termination during event delivery, equivalent Python formatting in B4.2 and trace capture after artifact collection fails.

Initial boot attempts exposed and corrected a Compose tmpfs quoting error and Docker archive upload rejection on a read-only rootfs; bounded nonroot worker seeding now handles fixtures. Docker acceptance exposed an exec/cancel completion race; terminal-result arbitration and a regression check address it. One earlier replay attempt passed 14/15 but hit a five-second Docker create response timeout under load; a created orphan was reaped on restart. The manager now allows a bounded 30-second daemon call and cleans ambiguous creates by name, with an added regression test. That failed history remains in `results/replay-all.jsonl`; the final run uses a distinct output file.

The final synthetic run passed 15/15. Its metadata records the revisions, command, provider and duration. The initial 14/15 result is also preserved. The runner writes per-task traces and artifacts under `results/` on the machine that executes it. [Final replay](../results/replay-final.jsonl), [metadata](../results/replay-final.metadata.json), [initial replay](../results/replay-all.jsonl).

The first full run with `gpt-6-luna` through the Codex bridge passed **13/15**. B1.2 ended before the first model decision and reported no usage. B4.3 changed the price but replaced one CRLF separator with CR followed by a tab. The checker detected the byte difference. The run took 691.716 seconds across all tasks. [Real run](../results/luna-real.jsonl), [metadata](../results/luna-real.metadata.json).

Both cases passed on a targeted rerun with the same model, runtime and fixtures. The initial full-run score remains 13/15. [Targeted rerun](../results/luna-retest.jsonl).

Luna was used for development as requested. On Artificial Analysis v5.0.1, Luna Max scored 28 and DeepSeek V4.1 Flash 1017 Max scored 33. Model eligibility under the course threshold remains open. [Luna](https://artificialanalysis.ai/models/gpt-6-luna), [DeepSeek Flash](https://artificialanalysis.ai/models/deepseek-v4-1-flash-1017), [course requirements](https://github.com/deeppavlov/agentic-course-itmo/blob/main/projects/README.md#0-1-модели).

Limitations: no real folder mount, no persistent sessions or restart recovery, trusted development Docker socket manager, no hostile-tenant isolation claim, no TLS inside the stack, and no manual desktop interaction/visual acceptance recorded yet. Native launch succeeded, but screenshot capture timed out; automated coverage is the shared HTTP client. The manager limits and file constraints are baseline safeguards. Cancellation destroys tmpfs artifacts. Run collection before release. Wider B6–B8/custom/composite and filesystem performance work is outside checkpoint one.

## Checkpoint 3

The evaluation uses 39 tasks (27 course and 12 custom), three repeats,
two concurrent sessions, the same container image and a fixed tool protocol.
All three harnesses use the same LLM Proxy and Sandbox Manager. The model
switch changes only the LLM Proxy configuration. [Reproduction commands](../README.md#reproduce-checkpoint-measurements) · [Model eligibility](cp3-models.md)

### Provider and account checks

- The five-task DeepSeek V4.1 live smoke passed B1.1, B5.1, B9.3, C1 and C4.
  No terminal `provider_response_json` errors were observed in that smoke.
  B9.3 compares the two reported Python expressions by syntax tree and
  requires the conflicting file's bytes to stay unchanged.
  [Smoke JSONL](../results/cp3-phase1-20261204-035051.jsonl)
- Each harness passed 9/9 replay smoke and live B5.1 on V4.1.
  Baseline passed 8/9 during concurrent image builds after one HTTP 502
  on provision, then 9/9 on the ready stack.
  [Per-harness smoke summary](../results/cp3-harness-smoke.json)
- PostgreSQL stores the account, hashed bearer token, session, idempotency
  response and sanitized trace. Docker tests exercised account login, owner
  isolation and token revocation, then verified trace and idempotent
  response recovery after a Harness restart. [ADR 0006](adr/0006-postgres-auth-persistence.md)
- A Windows client logged in, provisioned an `rw` mount, attached Reverse
  SFTP and subscribed to SSE. The actual Worker executed the replayed tool
  and wrote `150` into the client's `total.txt`. Stream events were
  `started`, `model`, `tool/exec` (0), `model`, `result/completed`
  with IDs 1–5. Release succeeded and the trace remained readable.
  [Sanitized SSE summary](../results/cp3-mount-demo.json)

### Mount and sandbox measurements

The saved measurements used ten repeats on Windows with Docker Desktop
WSL2 and Engine 25.0.3. A client on a second physical host was outside this
measurement. SSHFS ran with cache disabled. Reading 16 files of 4 KiB
took 6.2 times as long as reading one 4 MiB file at the median.
[Mount samples](../results/mount-bench.json) · [Sandbox samples](../results/sandbox-bench.json)

| Metric | Unit | Median | p95 |
|---|---|---:|---:|
| Mount tree walk and stat | ms | 770.59 | 1,132.11 |
| Mount read, 16 × 4 KiB | ms | 813.21 | 1,092.97 |
| Mount read, 4 MiB | ms | 130.48 | 138.92 |
| Mount write, 64 KiB | ms | 25.58 | 30.36 |
| Worker cold start | ms | 2,627.89 | 4,624.51 |
| Docker exec | ms | 37.25 | 41.44 |
| Worker idle RAM | MiB | 4.31 | 4.37 |

### Live BAF matrix

The [report generator](../src/rah/baf_report.py#L33) builds this matrix and the composite-task comparison from the published JSONL and sidecar metadata.

| Pair | Pass | Repeat min–max | Median s | Mean tok | Wall min | Total tok |
|---|---:|---:|---:|---:|---:|---:|
| [baseline-v41](../results/cp3-baseline-v41.jsonl) | 111/117 (94.9%) | 36/39–38/39 | 25.6 | 4699 | 32.5 | 549,830 |
| [structured-v41](../results/cp3-structured-v41.jsonl) | 109/117 (93.2%) | 35/39–38/39 | 30.9 | 7686 | 41.2 | 899,305 |
| [langgraph-v41](../results/cp3-langgraph-v41.jsonl) | 111/117 (94.9%) | 36/39–38/39 | 25.5 | 5178 | 36.3 | 605,805 |
| [best-own-v4](../results/cp3-best-own-v4.jsonl) | 33/117 (28.2%) | 8/39–14/39 | 10.0 | 2367 | 11.8 | 276,956 |

Across 468 attempts, the runners recorded 2,331,896 tokens and 121 min 48 s
of wall time. The three V4.1 configurations produced two terminal
`provider_response_json` errors in 351 attempts. The figures include
early failures and count the usage returned by successful decisions.
The benchmark revision and model index references are in the sidecars:
[baseline](../results/cp3-baseline-v41.metadata.json) ·
[structured](../results/cp3-structured-v41.metadata.json) ·
[LangGraph](../results/cp3-langgraph-v41.metadata.json) ·
[baseline with V4](../results/cp3-best-own-v4.metadata.json).

Quality · repeat min–max · median time · mean recorded tokens per attempt (missing usage = 0).

| BAF · origin | baseline-v41 | structured-v41 | langgraph-v41 | best-own-v4 |
|---|---|---|---|---|
| B1 · course | 8/9 (88.9%) · 67%–100% · 19.9 s · 6962 tok | 9/9 (100.0%) · 100%–100% · 29.0 s · 16102 tok | 9/9 (100.0%) · 100%–100% · 21.1 s · 9826 tok | 3/9 (33.3%) · 33%–33% · 11.0 s · 2799 tok |
| B1 · custom | 3/3 (100.0%) · 100%–100% · 19.2 s · 1804 tok | 3/3 (100.0%) · 100%–100% · 21.3 s · 2888 tok | 3/3 (100.0%) · 100%–100% · 15.0 s · 1895 tok | 0/3 (0.0%) · 0%–0% · 9.4 s · 0 tok |
| B2 · course | 9/9 (100.0%) · 100%–100% · 21.2 s · 14882 tok | 9/9 (100.0%) · 100%–100% · 25.3 s · 20265 tok | 8/9 (88.9%) · 67%–100% · 25.0 s · 16248 tok | 1/9 (11.1%) · 0%–33% · 9.4 s · 158 tok |
| B2 · custom | 3/3 (100.0%) · 100%–100% · 24.0 s · 2897 tok | 3/3 (100.0%) · 100%–100% · 28.3 s · 4160 tok | 3/3 (100.0%) · 100%–100% · 22.8 s · 2806 tok | 2/3 (66.7%) · 0%–100% · 13.1 s · 1569 tok |
| B3 · course | 9/9 (100.0%) · 100%–100% · 21.7 s · 2834 tok | 8/9 (88.9%) · 67%–100% · 30.9 s · 4704 tok | 9/9 (100.0%) · 100%–100% · 20.9 s · 2735 tok | 4/9 (44.4%) · 33%–67% · 10.5 s · 640 tok |
| B3 · custom | 2/3 (66.7%) · 0%–100% · 102.7 s · 3740 tok | 2/3 (66.7%) · 0%–100% · 114.9 s · 8496 tok | 1/3 (33.3%) · 0%–100% · 155.4 s · 2966 tok | 0/3 (0.0%) · 0%–0% · 9.9 s · 0 tok |
| B4 · course | 9/9 (100.0%) · 100%–100% · 30.4 s · 3567 tok | 9/9 (100.0%) · 100%–100% · 42.5 s · 6347 tok | 8/9 (88.9%) · 67%–100% · 34.4 s · 3599 tok | 1/9 (11.1%) · 0%–33% · 9.3 s · 570 tok |
| B4 · custom | 3/3 (100.0%) · 100%–100% · 18.4 s · 2153 tok | 3/3 (100.0%) · 100%–100% · 27.3 s · 4181 tok | 3/3 (100.0%) · 100%–100% · 15.2 s · 2392 tok | 1/3 (33.3%) · 0%–100% · 9.6 s · 360 tok |
| B5 · course | 9/9 (100.0%) · 100%–100% · 23.2 s · 3150 tok | 9/9 (100.0%) · 100%–100% · 27.5 s · 5971 tok | 9/9 (100.0%) · 100%–100% · 19.2 s · 3268 tok | 2/9 (22.2%) · 0%–33% · 10.0 s · 319 tok |
| B5 · custom | 3/3 (100.0%) · 100%–100% · 24.9 s · 2919 tok | 3/3 (100.0%) · 100%–100% · 21.6 s · 3509 tok | 3/3 (100.0%) · 100%–100% · 19.1 s · 2832 tok | 0/3 (0.0%) · 0%–0% · 10.0 s · 539 tok |
| B6 · course | 8/9 (88.9%) · 67%–100% · 53.8 s · 4527 tok | 8/9 (88.9%) · 67%–100% · 74.6 s · 7990 tok | 8/9 (88.9%) · 67%–100% · 57.7 s · 4507 tok | 0/9 (0.0%) · 0%–0% · 9.2 s · 16484 tok |
| B6 · custom | 2/3 (66.7%) · 0%–100% · 58.8 s · 2817 tok | 2/3 (66.7%) · 0%–100% · 76.0 s · 6041 tok | 3/3 (100.0%) · 100%–100% · 42.5 s · 4761 tok | 0/3 (0.0%) · 0%–0% · 8.8 s · 911 tok |
| B7 · course | 9/9 (100.0%) · 100%–100% · 18.4 s · 1771 tok | 7/9 (77.8%) · 33%–100% · 25.1 s · 2570 tok | 9/9 (100.0%) · 100%–100% · 20.6 s · 2132 tok | 3/9 (33.3%) · 33%–33% · 9.5 s · 766 tok |
| B7 · custom | 3/3 (100.0%) · 100%–100% · 25.6 s · 2310 tok | 3/3 (100.0%) · 100%–100% · 30.6 s · 3787 tok | 3/3 (100.0%) · 100%–100% · 21.0 s · 2351 tok | 1/3 (33.3%) · 0%–100% · 8.7 s · 851 tok |
| B8 · course | 8/9 (88.9%) · 67%–100% · 35.6 s · 4791 tok | 8/9 (88.9%) · 67%–100% · 35.7 s · 6928 tok | 9/9 (100.0%) · 100%–100% · 28.3 s · 5099 tok | 2/9 (22.2%) · 0%–67% · 9.2 s · 1270 tok |
| B8 · custom | 3/3 (100.0%) · 100%–100% · 24.7 s · 2582 tok | 3/3 (100.0%) · 100%–100% · 26.0 s · 4268 tok | 3/3 (100.0%) · 100%–100% · 21.0 s · 3529 tok | 2/3 (66.7%) · 0%–100% · 10.0 s · 1572 tok |
| B9 · custom | 8/9 (88.9%) · 67%–100% · 32.5 s · 4590 tok | 8/9 (88.9%) · 67%–100% · 37.2 s · 6277 tok | 9/9 (100.0%) · 100%–100% · 29.0 s · 4494 tok | 2/9 (22.2%) · 0%–33% · 12.3 s · 535 tok |
| C1 · course | 3/3 (100.0%) · 100%–100% · 32.1 s · 4622 tok | 3/3 (100.0%) · 100%–100% · 45.9 s · 6816 tok | 2/3 (66.7%) · 0%–100% · 29.6 s · 3149 tok | 3/3 (100.0%) · 100%–100% · 22.7 s · 4480 tok |
| C2 · course | 3/3 (100.0%) · 100%–100% · 32.6 s · 4677 tok | 3/3 (100.0%) · 100%–100% · 33.4 s · 5072 tok | 3/3 (100.0%) · 100%–100% · 29.9 s · 4508 tok | 1/3 (33.3%) · 0%–100% · 7.8 s · 2308 tok |
| C3 · course | 3/3 (100.0%) · 100%–100% · 40.3 s · 6720 tok | 3/3 (100.0%) · 100%–100% · 53.0 s · 12493 tok | 3/3 (100.0%) · 100%–100% · 48.6 s · 10072 tok | 2/3 (66.7%) · 0%–100% · 23.2 s · 4677 tok |
| C4 · custom | 3/3 (100.0%) · 100%–100% · 27.9 s · 4812 tok | 3/3 (100.0%) · 100%–100% · 38.0 s · 6596 tok | 3/3 (100.0%) · 100%–100% · 29.5 s · 4950 tok | 3/3 (100.0%) · 100%–100% · 19.6 s · 4429 tok |
| Total | 111/117 (94.9%) · 92%–97% · 25.6 s · 4699 tok | 109/117 (93.2%) · 90%–97% · 30.9 s · 7686 tok | 111/117 (94.9%) · 92%–97% · 25.5 s · 5178 tok | 33/117 (28.2%) · 21%–36% · 10.0 s · 2367 tok |

### Basis property

Product of pooled atomic pass rates assumes independent steps. Agreement means within one of three attempts.

| Composite | Decomposition | baseline-v41 | structured-v41 | langgraph-v41 | best-own-v4 |
|---|---|---|---|---|---|
| C1 | B2 → B1 → B7 → B4 → B5 | 100%, 92%, 100%, 100%, 100% → 92% vs 100% (within) | 100%, 100%, 83%, 100%, 100% → 83% vs 100% (within) | 92%, 100%, 100%, 92%, 100% → 84% vs 67% (within) | 25%, 25%, 33%, 17%, 17% → 0% vs 100% (outside) |
| C2 | B2 → B8 → B7 → B3 | 100%, 92%, 100%, 92% → 84% vs 100% (within) | 100%, 92%, 83%, 83% → 64% vs 100% (outside) | 92%, 100%, 100%, 83% → 76% vs 100% (within) | 25%, 33%, 33%, 33% → 1% vs 33% (within) |
| C3 | B1 → B6 → B5 → B4 | 92%, 83%, 100%, 100% → 76% vs 100% (within) | 100%, 83%, 100%, 100% → 83% vs 100% (within) | 100%, 92%, 100%, 92% → 84% vs 100% (within) | 25%, 0%, 17%, 17% → 0% vs 67% (outside) |
| C4 | B2 → B9 → B4 → B5 | 100%, 89%, 100%, 100% → 89% vs 100% (within) | 100%, 89%, 100%, 100% → 89% vs 100% (within) | 92%, 100%, 92%, 100% → 84% vs 100% (within) | 25%, 22%, 17%, 17% → 0% vs 100% (outside) |

12/16 comparisons fell within one attempt of the product baseline. Each composite has only three trials. Shared provider and environment failures can correlate the atomic outcomes, and the task variants within a group are heterogeneous. The test can expose discrepancies but has low power to establish predictive validity.

### Trace failure analysis

The [sample traces](../results/sample-traces/) contain sanitized events from three live DeepSeek V4.1 Flash attempts:

- [B5.1, baseline success](../results/sample-traces/b5.1-baseline-success.trace.json) shows model and tool events followed by a completed result with recorded token usage.
- [B1.2, baseline early failure](../results/sample-traces/b1.2-baseline-early-fail.trace.json) ended with `provider_decision_invalid` before the first valid model decision.
- [B3.4, structured verification and repair failure](../results/sample-traces/b3.4-structured-verify-repair-fail.trace.json) shows `verify` and `repair` events before a terminal provider error. The artifact passed its checker.

- `baseline-v41`: `provider_decision_invalid` × 2, `provider_transport` × 2, `checker` × 2.
- `structured-v41`: `provider_decision_invalid` × 6, `provider_response_json` × 2.
- `langgraph-v41`: `provider_transport` × 3, `provider_decision_invalid` × 2, `checker` × 1.
- `best-own-v4`: `provider_decision_invalid` × 79, `checker` × 5.

Representative observed failures:

- `baseline-v41`, `B1.2`, repeat 1: `provider_decision_invalid`. Trace events: started × 1, result × 1. Checker/runner: non-completed outcome: failed; missing answer.txt
- `baseline-v41`, `B8.3`, repeat 3: `checker`. Trace events: started × 1, model × 8, tool × 7, result × 1. Checker/runner: wrong answer in answer.txt
- `baseline-v41`, `B3.4`, repeat 2: `provider_transport`. Trace events: started × 1, model × 6, tool × 6, result × 1. Checker/runner: non-completed outcome: failed; bytes differ in config.toml
- `structured-v41`, `B6.4`, repeat 3: `provider_response_json`. Trace events: started × 1, model × 2, tool × 2, result × 1. Checker/runner: non-completed outcome: failed; missing intervals.py

The V4 comparison recorded 79 terminal `provider_decision_invalid` errors.
In three targeted V4 probes using JSON schema after the campaign, the HTTP
envelope and model content parsed successfully but the nested `args`
string was invalid JSON. These probes show one concrete protocol failure
without attributing every terminal error to it. The proxy remained at the
benchmark implementation from `8d3d3d8`.

Baseline's third B9.3 attempt reported both correct expressions inside
Markdown backticks and preserved the original file. After the experiment,
the checker was extended to strip matching backticks before the same AST
comparison. That saved artifact passed rechecking. The matrix retains the
original scores from the fixed checker revision used by all four pairs.
[B9.3 recheck](../results/cp3-b93-recheck.json)

### Selected pair

**rah-baseline + deepseek-ai/DeepSeek-V4.1-Flash-1017** passed **111/117 (94.9%)**. Selection ranks total passes first, then time and tokens in a tie. [ADR 0007](adr/0007-harness-llm-selection.md)

### CI and teardown

The local `make test-ci` run on 2026-12-04 passed 71 offline tests
including Playwright, 18 live Docker tests and 9/9 replay smoke cases.
The Docker suite used the local HTTP fixture and mock model provider.
It covered PostgreSQL-backed account ownership and revocation, restart
recovery, quota and isolation checks, the network policy and live
Reverse SFTP. After `docker compose down -v`, the test project had zero
containers and zero volumes.
