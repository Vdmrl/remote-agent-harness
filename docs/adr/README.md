# Architecture decisions

- [0001 Own Python harness](0001-own-harness.md): accepted.
- [0002 Docker sandbox boundary](0002-docker-sandboxes.md): accepted for trusted development.
- [0003 HTTP/SSE and original session model](0003-protocols-sessions.md) — transports accepted, storage and authentication superseded by 0006.
- [0004 Reverse SFTP and SSHFS workspace](0004-mounting.md): accepted for checkpoint two.
- [0005 Sandbox network policy](0005-network-policy.md) — accepted for checkpoint two.
- [0006 PostgreSQL, accounts and session persistence](0006-postgres-auth-persistence.md) — accepted for checkpoint three.
- [0007 Harness and model selection](0007-harness-llm-selection.md) — accepted for checkpoint three.

Accepted records describe implementation choices; executed checks are recorded separately in [report.md](../report.md).

## A-10 coverage

| Required decision | Current ADR |
|---|---|
| Harness | [0001](0001-own-harness.md), [0007](0007-harness-llm-selection.md) |
| Sandbox and launch mechanism | [0002](0002-docker-sandboxes.md) |
| Client ↔ server transport | [0003](0003-protocols-sessions.md), confirmed in [0006](0006-postgres-auth-persistence.md) |
| Harness ↔ sandbox transport | [0003](0003-protocols-sessions.md), confirmed in [0006](0006-postgres-auth-persistence.md) |
| Mount mechanism | [0004](0004-mounting.md) |
| Session model | [0006](0006-postgres-auth-persistence.md) |
| Network policy | [0005](0005-network-policy.md) |
| BAF-based harness and LLM selection | [0007](0007-harness-llm-selection.md) |
