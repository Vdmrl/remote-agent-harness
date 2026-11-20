# ADR 0005 — Sandbox network policy

Status: Accepted

The default profile is `none`. Docker creates the worker without networking.
The opt-in `allowlist` profile attaches only to the project’s internal bridge,
without a host-side bridge address. The worker uses a numeric HTTP/HTTPS proxy
endpoint. Its DNS upstream points to its own loopback, and its environment
contains only fixed worker settings and proxy addresses.

The proxy accepts HTTP and CONNECT for exact operator-configured DNS names and
ports. It rejects IP literals, unlisted authorities, internal service names,
and DNS results containing nonpublic addresses. It opens sockets with the
validated IP addresses. This prevents resolving an unchecked address after
validation. The proxy has a separate uplink and shares no control-plane network.
CI replaces the external uplink with an internal network and an HTTP fixture.

Set `SANDBOX_EGRESS_ALLOWLIST=downloads.example.org:443` on the server and
request it with `uv run rah provision --network-profile allowlist`. An empty
allowlist denies all destinations.

Worker DNS forwarding can enable exfiltration. The proxy resolves fixed
allowlist names only. Approved endpoints still receive any data sent to them,
including through CONNECT, whose protocol is opaque to the proxy. Keep the
allowlist narrow and avoid shared services that forward arbitrary traffic.
Restrict host-level routes and NAT so public-looking addresses cannot map to
private services. Docker Engine and the admin-provided network are trusted.
An internal bridge is shared by allowlist workers in the same project.

Host iptables rules can enforce packet-level policies but require privileged,
platform-specific host changes and do not naturally validate HTTP authorities.
Envoy or Squid can provide richer auditing and traffic policy, but introduce
more deployment and configuration overhead for this exact-match forward proxy.
