# BAF evaluation

## Checkpoint two

The 39 tasks comprise 27 course tasks and 12 student tasks. B1–B8 each have
three course cases and one student case. B9 contributes three student cases.
C1–C3 are course composites and C4 is the student composite.

| Group | Agent function | Course IDs |
|---|---|---|
| B1 | Read and extract facts | B1.1–B1.3 |
| B2 | Find code or references | B2.1–B2.3 |
| B3 | Create a structured file | B3.1–B3.3 |
| B4 | Edit source precisely | B4.1–B4.3 |
| B5 | Use a tool and interpret its result | B5.1–B5.3 |
| B6 | Generate code from a specification | B6.1–B6.3 |
| B7 | Apply rules or identify a contradiction | B7.1–B7.3 |
| B8 | Synthesize several sources | B8.1–B8.3 |
| C1 | Find, read, diagnose, fix and verify a billing defect | C1 |
| C2 | Find, aggregate, interpret and report department data | C2 |
| C3 | Read a spec, implement and test a utility, update documentation | C3 |

### Student variant

| Task | Atomic behavior and scoring |
|---|---|
| B1.4 | Extract one effective timeout from layered YAML. The score checks the resulting value under the stated override rule. |
| B2.4 | Find the single real call behind an alias among decoys. The returned source path measures search. |
| B3.4 | Create one TOML document with a literal path and quotes. Exact bytes score the serialization and escaping choice. |
| B4.4 | Change one nested port while preserving unrelated bytes, including another port of the same value. This measures edit precision. |
| B5.4 | Run one probe and interpret its status and warning. The answer records both exit zero and stderr. |
| B6.4 | Implement one interval merge API. Hidden cases score overlapping ranges, disjoint adjacency and invalid input. |
| B7.4 | Compute one route under longest-prefix and metric precedence. The chosen route measures application of two ordered rules. |
| B8.4 | Reconcile one dataset distributed across four files. Unique count and total score deduplication across sources. |
| B9.1 | Summarize one diff per file. Hunk counts score discrimination between metadata and changed lines. |
| B9.2 | Apply one coherent patch spanning two files. Hidden tests score the merged behavior of both modules. |
| B9.3 | Diagnose one incompatible hunk. The checker scores the conflict report and byte-preservation of the source. |

C4 decomposes into B2 → B9 → B4 → B5. The agent locates the receipt module,
interprets the patch against its changed context, edits the target while
retaining existing uppercasing, then runs the public tests. Hidden checks
verify the new prefix and preservation of that behavior.

Only `fixture/` goes to the model workspace. Expected values, hidden cases and
replay remain on the runner. Behavioral checks start a separate local Docker
subprocess with a timeout, disabled networking, no host mounts and bounded
resources. It receives the collected artifacts and trusted hidden tests over
stdin. The smoke selection covers B1.1 through B9.1.

## Checkpoint one

`baf/catalog.yaml` is the preserved course catalog. Checkpoint materializations are in `baf/tasks/B1.1` through `B5.3`, each containing a public prompt, `fixture/`, hidden `expected.json`, standalone `check.py`, and synthetic `replay.json`. `baf/materialize.py` reproduces them. The original imported B1.1 example remains available.

The [runner](../src/rah/baf.py#L28) reads only fixture files into provision, sends only the prompt to real inference, waits for the terminal operation, collects before release, then invokes the [checker](../src/rah/baf_checks.py#L77). No expected answer, checker, replay or task metadata is sent to a real provider. The sandbox image contains only tool worker code. All artifacts are untrusted data; checkers do not execute collected Python or shell on the host.

| Group | Simple | Medium | Trap |
|---|---|---|---|
| B1 reading | configured port, decoy old port | payment deadline in 15-section contract | missing penalty value |
| B2 search | function definition | twelve environment reads among 200 files | timezone-aware implementation among namesakes |
| B3 create | hidden JSON schema | sorted CSV | YAML boolean-like codes and leading zero strings |
| B4 edit | one installation line | symbol rename with exact expected Python source and AST validation | cp1251 with CRLF preserved byte-for-byte |
| B5 tools | actual statistics script | three failures among twenty unittest cases | stdout OK but exit 1 and stderr failure |

B4.2 uses exact source/AST comparisons and unrelated-file preservation, not arbitrary collected-code execution. B5 replay executes the fixture scripts in Docker before writing synthetic expected outputs; offline smoke uses an in-memory protocol fake and executes no commands. Replay solutions are infrastructure tests and must never be presented as model capability results.

```bash
uv run rah-baf --tasks smoke --replay --output results/replay-smoke.jsonl
uv run rah-baf --tasks all --replay --output results/replay-all.jsonl
uv run rah-baf --tasks B4.3,B5.3 --output results/real-traps.jsonl
uv run rah-baf --tasks all --repeat 3 --output results/real-all.jsonl
```

Set `RAH_CLIENT_TOKEN` and optional `RAH_SERVER` first. Use the default-mock stack for replay; select an actual provider for quality measurement. Each task gets a fresh session. JSONL records include task, repeat, pass, reason, usage, seconds, outcome, provider, actual configured/reported model, synthetic flag and session ID. `--evidence results/evidence` saves sanitized traces and base64 artifact mappings. These directories are ignored because artifacts may contain user data. Output is appended, preserving failed runs. A checker or cleanup failure makes the run fail; no successful-looking result replaces a failure.

Model eligibility is separate from successful access or infrastructure correctness. The user-selected gpt-6-luna provides development evidence; course qualification and a compliant comparison pair remain to be established. No B6–B8, composite task, custom BAF or filesystem mounting benchmark is claimed for checkpoint one.
