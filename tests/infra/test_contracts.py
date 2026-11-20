import pytest
from jsonschema import ValidationError
from rah.common import validate_payload, wire_schema


def test_contract_entrypoints_reject_invalid_before_effects():
    validate_payload("client-server", "provision", {"files": {}})
    validate_payload("harness-sandbox", "exec", {"request_id": "one", "tool": "exec", "args": {"command": "true"}})
    for name, kind, body in [
        ("client-server", "provision", {"files": [], "secret": "value"}),
        ("client-server", "run", {"request_id": "one", "prompt": ""}),
        ("harness-sandbox", "provision", {"session_id": "../host", "files": {}}),
        ("harness-sandbox", "exec", {"request_id": "one", "tool": "host-shell"}),
        ("harness-sandbox", "exec", {"request_id": "one", "tool": "list", "timeout": 121}),
        ("harness-sandbox", "collect", {}),
    ]:
        with pytest.raises(ValidationError):
            validate_payload(name, kind, body)
    for name in ["client-server", "harness-sandbox"]:
        assert wire_schema(name)["$id"].endswith(":0")


@pytest.mark.parametrize("name,server_fields", [
    ("client-server", {}),
    ("harness-sandbox", {"session_id": "a" * 32}),
])
def test_mount_contract_separates_seed_and_mount(name, server_fields):
    mount = {"workspace_mode": "mount", "mount_mode": "rw"}
    validate_payload(name, "provision", {**server_fields, **mount})
    validate_payload(name, "provision", {**server_fields, "files": {}})
    for invalid in ({"workspace_mode": "mount"}, {"mount_mode": "ro", "files": {}},
                    {**mount, "files": {"sample": "YQ=="}}):
        with pytest.raises(ValidationError):
            validate_payload(name, "provision", {**server_fields, **invalid})
    with pytest.raises(ValidationError):
        validate_payload(name, "attach", {"sftp_host_key": "not a public key"})
