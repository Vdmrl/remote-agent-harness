# Egress Proxy

`src/rah/egress_proxy.py` serves Workers in the allowlist network profile. It validates HTTP and CONNECT destinations against configured hosts and ports before connecting. Built from the root Dockerfile `runtime` target. See [ADR 0005](../../docs/adr/0005-network-policy.md).
