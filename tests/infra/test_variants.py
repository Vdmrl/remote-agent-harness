import json

import pytest

from rah import harness
from rah.agent_variants import HARNESS_NAMES, STRUCTURED

FINAL = {"kind": "final", "tool": "none", "args": "{}", "text": "done"}
WRITE = {"kind": "tool", "tool": "write", "args": '{"path":"out.txt","content":"ok"}', "text": ""}


@pytest.mark.parametrize("name", HARNESS_NAMES)
def test_variants_forward_only_to_proxy_and_sandbox(monkeypatch, name):
    models, tools = [], []
    decisions = iter([WRITE.copy(), FINAL.copy(), FINAL.copy()])

    def upstream(url, method, body):
        assert method == "POST"
        if url == harness.LLM + "/v0/decision":
            models.append(list(body["messages"]))
            return {"decision": next(decisions), "usage": {"total_tokens": 2}}
        assert url == harness.SANDBOX + "/v0/sessions/example/exec"
        tools.append(body)
        return {"result": {"bytes": 2}}

    monkeypatch.setattr(harness, "remote", upstream)
    session = {"harness": name, "cancelled": False, "events": []}
    operation = {"request_id": "run", "state": "running"}
    harness.agent_loop("example", session, operation, {"prompt": "make file"})
    assert len(tools) == 1 and tools[0]["args"] == json.loads(WRITE["args"])
    assert operation["result"]["outcome"] == "completed"
    assert operation["result"]["harness"] == name
    assert operation["result"]["usage"]["total_tokens"] == (6 if name == STRUCTURED else 4)
    assert [event["type"] for event in session["events"]].count("verify") == int(name == STRUCTURED)


def test_structured_repairs_arguments_and_tool_errors_and_compacts_output(monkeypatch):
    invalid = {**WRITE, "args": "{}"}
    command = {"kind": "tool", "tool": "exec", "args": '{"command":"true"}', "text": ""}
    choices = iter([invalid, command, command, FINAL.copy(), FINAL.copy()])
    tools = iter([
        {"error": {"type": "command", "message": "nonzero"}, "exit_code": 1},
        {"stdout": "start" + 7500 * "x" + "end", "exit_code": 0},
    ])
    viewed = []

    def upstream(url, method, body):
        if url.endswith("/decision"):
            viewed.append(list(body["messages"]))
            return {"decision": next(choices), "usage": {}}
        return {"result": next(tools)}

    monkeypatch.setattr(harness, "remote", upstream)
    session = {"harness": STRUCTURED, "cancelled": False, "events": []}
    operation = {"request_id": "run", "state": "running"}
    harness.agent_loop("example", session, operation, {"prompt": "make file"})
    assert operation["result"]["outcome"] == "completed"
    assert [event["type"] for event in session["events"]].count("repair") == 2
    assert "path must be" in viewed[1][-1]["content"]
    assert "nonzero" in viewed[2][-1]["content"]
    output = viewed[3][-1]["content"]
    assert "start" in output and "omitted" in output and "end" in output and len(output) < 6300
