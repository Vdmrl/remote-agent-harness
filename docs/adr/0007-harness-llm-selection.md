# 0007 — Harness and model selection

Status: Accepted, 2026-12-04.

Use **rah-baseline + deepseek-ai/DeepSeek-V4.1-Flash-1017** as the recommended pair
for this deployment and task mix. The mock provider remains the default
for local development and CI.

## Evidence

All live pairs ran 39 cases with three repeats at concurrency 2. They
shared the Worker image, sandbox limits, fixtures, proxy, tool APIs and
scoring. Model calls and tool execution went through the same boundaries.
The fourth pair changes the model for the stronger of the two in-house
harnesses. LangGraph 1.2.25 is MIT-licensed. Model eligibility is recorded
in [cp3-models.md](../cp3-models.md).

| Harness | Model | Pass | Repeat min–max | Median s | Mean tok | Wall min |
|---|---|---:|---:|---:|---:|---:|
| rah-baseline | DeepSeek-V4.1-Flash-1017 | 111/117 (94.9%) | 36–38/39 | 25.6 | 4699 | 32.5 |
| rah-structured | DeepSeek-V4.1-Flash-1017 | 109/117 (93.2%) | 35–38/39 | 30.9 | 7686 | 41.2 |
| langgraph-react | DeepSeek-V4.1-Flash-1017 | 111/117 (94.9%) | 36–38/39 | 25.5 | 5178 | 36.3 |
| rah-baseline | DeepSeek-V4-Flash-0731 | 33/117 (28.2%) | 8–14/39 | 10.0 | 2367 | 11.8 |

We rank total passes first. Wall-clock time, then recorded token cost,
break a tie. The table shows median duration and mean recorded tokens
per attempted task. A failed or early-aborted request can reduce both
figures, and failed provider requests may have unreported billed tokens.

## Where the outcomes diverge

- B6: baseline-v41 10/12, structured-v41 10/12, langgraph-v41 11/12, best-own-v4 0/12.
- B4: baseline-v41 12/12, structured-v41 12/12, langgraph-v41 11/12, best-own-v4 2/12.
- B5: baseline-v41 12/12, structured-v41 12/12, langgraph-v41 12/12, best-own-v4 2/12.

These counts cover every attempt, including infrastructure and model
errors. Terminal diagnostics and representative traces are summarized in
[the report](../report.md#trace-failure-analysis). With three repeats,
task-level differences should be interpreted as observations for this
deployment.

## What the atomic basis predicts

We multiplied pooled atomic pass probabilities for the decomposition of
each composite C1–C4 and compared the product with its observed rate.
The independence assumption is a convenience. Shared failures, state
carried between tool calls and different fixture difficulty can shift
the result. With three trials per composite, a single pass changes the
rate by 33 percentage points. Keep the composite evaluation as a
separate acceptance check. [Basis table](../report.md#basis-property)

## Alternatives and follow-up

Baseline has the smallest loop and full observations. Structured adds
context compaction, bounded repair and a verification step. LangGraph
provides an explicit state graph with an additional pinned dependency.
DeepSeek V4 Flash 0731 provides a model alternative with the same
sandbox and tool surface. The raw comparison is regenerable with
`make report-cp3`.
