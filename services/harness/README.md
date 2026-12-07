# Harness

`src/rah/harness.py` owns messages, model decisions, tool dispatch, observations, events and one terminal result per run. It calls llm-proxy for inference and sandbox-manager for tools. PostgreSQL stores session, trace and idempotency history. Built from the root Dockerfile `runtime` target. See the [Harness guide](../../docs/harness.md).
