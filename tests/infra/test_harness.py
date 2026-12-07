import json
import asyncio
from copy import deepcopy
from hashlib import sha256
import threading
import time

import pytest
from fastapi.testclient import TestClient
from fastapi import HTTPException
from rah import harness, llm_proxy
from rah.protocol import decision


def test_release_reads_persisted_history_without_retaining_ram(monkeypatch):
    stored = {}
    monkeypatch.setattr(harness, "sessions", {})
    monkeypatch.setattr(harness, "provisions", {})
    monkeypatch.setattr(harness.db, "enabled", lambda: True)
    monkeypatch.setattr(harness.db, "reserve_session", lambda sid, *args: (sid, args[-1]))
    monkeypatch.setattr(harness.db, "save_state", lambda session, _: stored.update(
        {session["sid"]: deepcopy({k: v for k, v in session.items() if k != "provision_lock"})}
    ))
    monkeypatch.setattr(harness.db, "load_session", stored.get)
    monkeypatch.setattr(harness.db, "save_event", lambda *args: None)
    monkeypatch.setattr(harness, "remote", lambda *args: {"version": "0", "state": "released"})

    sid = harness.provision({"files": {}, "request_id": "create"}, "alice")["session_id"]
    session = harness.sessions[sid]
    body = {"request_id": "op", "prompt": "hello"}
    fingerprint = sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    op = {"request_id": "op", "state": "running", "fingerprint": fingerprint}
    session["operations"]["op"] = op
    harness.finish(session, op, {"outcome": "completed", "text": "done"})
    assert harness.release(sid, "alice")["state"] == "released"
    assert not harness.sessions and not harness.provisions
    assert stored[sid]["released"]
    assert harness.trace(sid, "alice")["events"] == session["events"]
    assert harness.result(sid, "alice")["text"] == "done"
    assert harness.run(sid, body, "alice")["state"] == "finished"
    with pytest.raises(HTTPException, match="unknown session"):
        harness.trace(sid, "bob")


def test_closed_session_fifo_bounds_both_memory_registries(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(harness, "sessions", {})
    monkeypatch.setattr(harness, "provisions", {})
    monkeypatch.setattr(harness, "remote", lambda *args: {})
    monkeypatch.setattr(harness, "CLOSED_SESSION_LIMIT", 1)

    first = harness.provision({"files": {}, "request_id": "first"}, "alice")["session_id"]
    second = harness.provision({"files": {}, "request_id": "second"}, "alice")["session_id"]
    active = harness.provision({"files": {}, "request_id": "active"}, "alice")["session_id"]
    harness.release(second, "alice")
    assert harness.provision({"files": {}, "request_id": "second"}, "alice")["session_id"] == second
    harness.release(first, "alice")
    assert set(harness.sessions) == {first, active}
    assert harness.provisions == {("alice", "first"): first, ("alice", "active"): active}


def test_loop_events_idempotency_and_owner(monkeypatch):
    harness.sessions.clear()
    script = [
        {"kind": "tool", "tool": "write", "args": '{"path":"answer.txt","content":"42"}', "text": ""},
        {"kind": "final", "tool": "none", "args": "{}", "text": "done"},
    ]
    calls = []
    usage = {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15}
    def upstream(url, method="GET", body=None, **kwargs):
        calls.append((url, body))
        if url.endswith("/decision"):
            return {"decision": script[body["step"]], "model": "test", "provider": "http", "synthetic": False, "usage": usage}
        if url.endswith("/exec"):
            return {"state": "finished", "result": {"bytes": 2}}
        return {"version": "0"}
    monkeypatch.setattr(harness, "remote", upstream)
    sid = harness.provision({"files": {}}, "alice")["session_id"]
    body = {"request_id": "one", "prompt": "write answer"}
    harness.run(sid, body, "alice")
    deadline = time.monotonic() + 2
    while harness.operation(sid, "one", "alice")["state"] != "finished" and time.monotonic() < deadline:
        time.sleep(.01)
    expected_usage = {key: value * 2 for key, value in usage.items()}
    assert harness.result(sid, "alice")["usage"] == expected_usage
    assert harness.run(sid, body, "alice")["state"] == "finished"
    assert sum(url.endswith("/exec") for url, _ in calls) == 1
    events = harness.trace(sid, "alice")["events"]
    assert sum(e["type"] == "result" for e in events) == 1
    assert events[-1]["data"]["usage"] == expected_usage
    assert "answer.txt" not in json.dumps(events) and "write answer" not in json.dumps(events)
    with pytest.raises(Exception) as caught:
        harness.result(sid, "bob")
    assert caught.value.status_code == 404
    client = TestClient(harness.app)
    from rah.common import headers as internal_headers
    headers = {**internal_headers("alice"), "Last-Event-ID": "2"}
    replay = client.get(f"/v0/sessions/{sid}/events", headers=headers)
    assert "id: 1\n" not in replay.text and "id: 3\n" in replay.text


def test_cancel_race_has_one_result(monkeypatch):
    harness.sessions.clear()
    entered, resume = threading.Event(), threading.Event()
    def upstream(url, method="GET", body=None, **kwargs):
        if url.endswith("/decision"):
            entered.set()
            resume.wait(2)
            return {"decision": {"kind": "final", "tool": "none", "args": "{}", "text": "late"}, "usage": {}}
        return {"state": "released"}
    monkeypatch.setattr(harness, "remote", upstream)
    sid = harness.provision({"files": {}}, "owner")["session_id"]
    harness.run(sid, {"request_id": "race", "prompt": "wait"}, "owner")
    assert entered.wait(1)
    harness.cancel(sid, "owner")
    resume.set()
    time.sleep(.05)
    assert harness.result(sid, "owner")["outcome"] == "cancelled"
    assert sum(e["type"] == "result" for e in harness.trace(sid, "owner")["events"]) == 1


def test_real_provider_rejects_synthetic_replay(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "http")
    with pytest.raises(Exception) as caught:
        llm_proxy.infer({"messages": [], "replay": []})
    assert caught.value.status_code == 400


def test_decision_args_must_be_object():
    with pytest.raises(ValueError):
        decision({"kind": "tool", "tool": "exec", "args": "[]", "text": ""})


def test_exec_completion_cannot_win_after_cancel_requested():
    s = {"cancelled": True, "events": [], "result": None}
    op = {"request_id": "race", "state": "running"}
    harness.finish(s, op, {"outcome": "failed", "error": {"type": "sandbox", "message": "container removed"}})
    assert op["state"] == "running"
    harness.finish(s, op, {"outcome": "cancelled", "error": {"type": "cancelled", "message": "removed"}})
    assert op["result"]["outcome"] == "cancelled"
    assert len(s["events"]) == 1


def test_provision_retry_recovers_reserved_identity_after_lost_response(monkeypatch):
    monkeypatch.setattr(harness, "sessions", {})
    monkeypatch.setattr(harness, "provisions", {})
    containers, calls = {}, []
    def upstream(url, method, body):
        sid = body["session_id"]
        assert harness.provisions[("owner", "seed")] == sid
        assert sid in harness.sessions
        containers.setdefault(sid, body["files"])
        calls.append(body)
        if len(calls) == 1:
            raise HTTPException(502, "successful manager response lost")
        return {"session_id": sid}
    monkeypatch.setattr(harness, "remote", upstream)
    body = {"request_id": "seed", "files": {"input": "aGVsbG8="}}
    with pytest.raises(HTTPException):
        harness.provision(body, "owner")
    sid = next(iter(containers))
    assert not harness.sessions[sid]["provisioned"]
    assert harness.provision(body, "owner")["session_id"] == sid
    assert harness.provision(body, "owner")["session_id"] == sid
    assert len(calls) == 2 and calls[0] == calls[1]
    assert list(containers) == list(harness.sessions) == [sid]
    assert harness.sessions[sid]["provisioned"]
    with pytest.raises(HTTPException) as caught:
        harness.provision({**body, "files": {}}, "owner")
    assert caught.value.status_code == 409 and len(calls) == 2


def test_release_frees_a_session_slot(monkeypatch):
    monkeypatch.setattr(harness, "sessions", {})
    monkeypatch.setattr(harness, "provisions", {})
    monkeypatch.setattr(harness, "remote", lambda *args: {"version": "0"})

    ids = [harness.provision({"files": {}, "request_id": f"seed-{index}"}, "owner")["session_id"]
           for index in range(128)]
    with pytest.raises(HTTPException) as caught:
        harness.provision({"files": {}, "request_id": "next"}, "owner")
    assert caught.value.status_code == 429

    harness.release(ids[0], "owner")
    assert harness.provision({"files": {}, "request_id": "seed-0"}, "owner")["session_id"] == ids[0]
    new_id = harness.provision({"files": {}, "request_id": "next"}, "owner")["session_id"]
    assert new_id not in ids
    with pytest.raises(HTTPException) as caught:
        harness.provision({"files": {}, "request_id": "another"}, "owner")
    assert caught.value.status_code == 429


def test_tool_previews_are_opt_in_live_only_and_owner_scoped(monkeypatch):
    monkeypatch.setattr(harness, "remote", lambda *args: {"state": "ready"})
    sid = "session"
    session = {"owner": "owner", "events": [], "operations": {}}
    monkeypatch.setattr(harness, "sessions", {sid: session})
    detail = harness.tool_preview({"command": "private argument"}, {"stdout": "private output"})
    harness.emit(session, "tool", {"tool": "exec", "exit_code": 0}, detail)
    from rah.common import headers as internal_headers
    headers = internal_headers("owner")
    with TestClient(harness.app) as client:
        base = f"/v0/sessions/{sid}"
        plain = client.get(base + "/events", headers=headers)
        verbose = client.get(base + "/events?details=true", headers=headers)
        trace = client.get(base + "/trace", headers=headers)
        forbidden = client.get(base + "/events?details=true", headers={**headers, "X-Owner": "other"})
    assert "private" not in plain.text and "private" not in trace.text
    assert "private argument" in verbose.text and "private output" in verbose.text
    assert forbidden.status_code == 404 and "private" not in forbidden.text
    assert len(harness.tool_preview({}, {"stdout": "x" * 10000})["stdout"]) < 2100


def test_mount_loss_finishes_run_and_releases_session(monkeypatch):
    op = {"request_id": "one", "state": "running"}
    s = {"owner": "owner", "events": [], "operations": {"one": op},
         "cancelled": False, "released": False, "mount": {"session_id": "session"}}
    monkeypatch.setattr(harness, "sessions", {"session": s})
    with pytest.raises(HTTPException) as caught:
        harness.mount_lost("session", "owner")
    assert caught.value.status_code == 404 and op["state"] == "running"

    harness.mount_lost("session", "")
    harness.mount_lost("session", "")
    assert s["released"] and s["mount_lost"]
    assert op["result"]["outcome"] == "failed"
    assert op["result"]["error"]["type"] == "sandbox"
    assert len(s["events"]) == 1


def test_sse_drains_terminal_event_when_finish_occurs_during_yield(monkeypatch):
    op = {"request_id": "one", "state": "running"}
    s = {"owner": "owner", "events": [], "operations": {"one": op}, "cancelled": False, "result": None}
    monkeypatch.setattr(harness, "sessions", {"session": s})
    harness.emit(s, "started", {"request_id": "one"})
    response = harness.events("session", after=0, last_event_id="", x_owner="owner")
    async def consume():
        chunks = [await anext(response.body_iterator)]
        # The stream has copied its pending events and is paused while sending one.
        harness.finish(s, op, {"outcome": "completed"})
        chunks.extend([chunk async for chunk in response.body_iterator])
        return "".join(chunks)
    output = asyncio.run(consume())
    assert "event: started" in output
    assert "event: result" in output and "id: 2\n" in output
