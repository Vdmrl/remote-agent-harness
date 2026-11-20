import socket

import pytest

from rah.egress_proxy import destinations, target


@pytest.mark.parametrize("value", ["harness:80", "harness.example:80", "127.0.0.1:80",
                                   "[::1]:80", "name.localhost:80", "name.example:0"])
def test_authority_rejected(value):
    with pytest.raises(ValueError):
        target(value)


def test_policy_resolves_only_approved_names_and_pins_public_addresses(monkeypatch):
    records = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.0.9", 443))]
    calls = []

    def resolve(host, port, **kwargs):
        calls.append((host, port))
        return records

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    allowlist = {("fixture.rah.test", 443)}
    with pytest.raises(ValueError):
        destinations("unlisted.rah.test:443", allowlist)
    assert not calls
    assert destinations("Fixture.rah.test:443", allowlist)[2] == records
    assert calls == [("fixture.rah.test.", 443)]
    records.append((socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 443)))
    with pytest.raises(ValueError, match="non-public"):
        destinations("fixture.rah.test:443", allowlist)
