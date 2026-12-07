"""Owned agent loop: messages -> model decision -> container tool -> observation."""
import hashlib
import json
import os
import re
import threading
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import Header, HTTPException
from fastapi.responses import StreamingResponse
from jsonschema import ValidationError

from rah import db
from rah.agent_variants import (
    BASELINE,
    HARNESS_NAMES,
    LANGGRAPH,
    REPAIR_LIMIT,
    STEP_LIMIT,
    STRUCTURED,
    compact,
    run_langgraph,
    validate_tool_args,
)
from rah.common import DIAGNOSTIC_CODES, app_for, remote, validate_payload
from rah.protocol import SYSTEM, decision

sessions = {}
provisions = {}
lock = threading.RLock()
SANDBOX = os.environ.get("SANDBOX_URL", "http://sandbox-manager:8000")
LLM = os.environ.get("LLM_URL", "http://llm-proxy:8000")
EPOCH = uuid.uuid4().hex
CLOSED_SESSION_LIMIT = 128


def reconcile_sandboxes():
    """Reap stale workers at startup and persist failures for runs interrupted by the restart."""
    if db.enabled():
        db.initialize()
    remote(SANDBOX + "/v0/reset", "POST", {"epoch": EPOCH})
    if db.enabled():
        for sid in db.interrupted_sessions():
            s = db.load_session(sid)
            s["released"] = True
            for op in s["operations"].values():
                finish(s, op, {"outcome": "failed", "error": {
                    "type": "sandbox", "message": "harness restarted; sandbox no longer available",
                }, "usage": {}}, force=True)
            db.save_state(s, "released")


@asynccontextmanager
async def lifespan(_app):
    """Reconcile sandbox state before accepting requests."""
    reconcile_sandboxes()
    yield


app = app_for("harness", lifespan=lifespan)


@app.get("/v0/connect")
def connect(x_owner: str = Header(default="")):
    """Confirm that the gateway has supplied an authenticated owner."""
    if not x_owner:
        raise HTTPException(403, "missing owner")
    return {"version": "0", "status": "connected"}


def owned(sid, owner):
    """Load a session from memory or PostgreSQL and enforce ownership."""
    if not owner:
        raise HTTPException(404, "unknown session")
    with lock:
        s = sessions.get(sid)
    if s is None and db.enabled():
        s = db.load_session(sid)
    if not s or s["owner"] != owner:
        raise HTTPException(404, "unknown session")
    return s


def emit(s, kind, data, details=None, op=None):
    """Append an ordered event, persisting sanitized data before making it visible to streams."""
    with lock:
        event = {"version": "0", "id": len(s["events"]) + 1, "type": kind, "data": data}
        if db.enabled():
            db.save_event(s, event, op)
        s["events"].append(event)
        if details is not None:
            previews = s.setdefault("event_details", {})
            previews[event["id"]] = details
            if len(previews) > 40:
                del previews[next(iter(previews))]
        return event


def tool_preview(args, observation):
    """Build bounded tool previews for live events."""
    def preview(value, limit):
        return value if len(value) <= limit else value[:limit] + " … (truncated)"

    encoded = json.dumps(args)
    details = {"args": args if len(encoded) <= 4096 else preview(encoded, 4096)}
    for field in ("stdout", "stderr"):
        if isinstance(observation.get(field), str):
            details[field] = preview(observation[field], 2048)
    return details


def finish(s, op, result, force=False):
    """Record the terminal result once and persist it with the idempotent operation response."""
    with lock:
        if op["state"] == "finished":
            return
        if s["cancelled"] and result["outcome"] != "cancelled" and not force:
            return
        op.update(state="finished", result={"version": "0", **result})
        s["result"] = op["result"]
        problem = result.get("error") or {}
        code = problem.get("code")
        event_data = {
            "request_id": op["request_id"],
            "outcome": result["outcome"],
            "error_type": problem.get("type"),
            "error_code": code if isinstance(code, str) and code in DIAGNOSTIC_CODES else None,
            "model": result.get("model"),
            "provider": result.get("provider"),
            "usage": result.get("usage", {}),
            "seconds": result.get("seconds", 0),
        }
        emit(s, "result", event_data, op=op)


@app.post("/v0/sessions")
def provision(body: dict, x_owner: str = Header(default="")):
    """Reserve a session and create its sandbox, reusing the reservation on a retry."""
    validate_payload("client-server", "provision", body)
    if not x_owner:
        raise HTTPException(403, "missing owner")
    rid = body.get("request_id")
    harness = body.get("harness", os.getenv("HARNESS_IMPL", BASELINE))
    if harness not in HARNESS_NAMES:
        raise ValueError("unknown harness implementation")
    workspace = {"files": body.get("files", {})}
    if body.get("network_profile") == "allowlist":
        workspace["network_profile"] = "allowlist"
    if body.get("workspace_mode") == "mount":
        workspace.update(workspace_mode="mount", mount_mode=body["mount_mode"])
    identity = workspace if harness == BASELINE else {**workspace, "harness": harness}
    fingerprint = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    with lock:
        key = (x_owner, rid)
        if rid and key in provisions:
            sid = provisions[key]
            if sessions[sid]["fingerprint"] != fingerprint:
                raise HTTPException(409, "provision request_id conflict")
        else:
            sid = uuid.uuid4().hex
            if db.enabled():
                reservation = db.reserve_session(sid, x_owner, harness, os.getenv("LLM_MODEL"),
                                                 workspace, rid, fingerprint)
                if reservation is None:
                    raise HTTPException(429, "active session capacity reached; release a session before provisioning")
                prior, prior_fingerprint = reservation
                if prior_fingerprint != fingerprint:
                    raise HTTPException(409, "provision request_id conflict")
                if prior != sid:
                    historical = db.load_session(prior)
                    if historical["workspace_mode"] == "mount":
                        raise HTTPException(409, "mount ticket expired; use a new request_id")
                    return {"version": "0", "session_id": prior, "harness": harness}
            elif sum(not session["released"] for session in sessions.values()) >= 128:
                raise HTTPException(429, "active session capacity reached; release a session before provisioning")
            sessions[sid] = {
                "sid": sid, "owner": x_owner, "harness": harness, "fingerprint": fingerprint,
                "events": [], "operations": {}, "result": None, "cancelled": False,
                "released": False, "provisioned": False, "provision_lock": threading.Lock(),
                "provision_key": key if rid else None,
            }
            if rid:
                provisions[key] = sid
        s = sessions[sid]
    with s["provision_lock"]:
        if not s["provisioned"]:
            # Retain the reserved ID after an ambiguous response; retry only this identity.
            result = remote(SANDBOX + "/v0/sessions", "POST", {"session_id": sid, "harness_epoch": EPOCH, **workspace})
            if "mount_mode" in workspace:
                s["mount"] = result["mount"]
                s["mount_attached"] = False
            if db.enabled():
                db.save_state(s, "ready")
            s["provisioned"] = True
    result = {"version": "0", "session_id": sid, "harness": s["harness"]}
    if s.get("mount"):
        result["mount"] = s["mount"]
    return result


@app.post("/v0/sessions/{sid}/attach")
def attach(sid: str, body: dict, x_owner: str = Header(default="")):
    """Attach the reverse SSH workspace before allowing a mounted session to run."""
    validate_payload("client-server", "attach", body)
    s = owned(sid, x_owner)
    if not s.get("mount") or s["released"] or s["cancelled"] or s.get("closing"):
        raise HTTPException(409, "mount session unavailable")
    result = remote(SANDBOX + f"/v0/sessions/{sid}/attach", "POST", body)
    s["mount_attached"] = True
    return result


def agent_loop(sid, s, op, body):
    """Choose model actions and dispatch tools until the run reaches a terminal result."""
    started = time.monotonic()
    implementation = s.get("harness", BASELINE)
    replay = "replay" in body
    structured = implementation == STRUCTURED and not replay
    system = SYSTEM
    if implementation == LANGGRAPH and not replay:
        system += "\nUse each tool observation as evidence for your next action. Follow the user's output format exactly."
    messages = [{"role": "system", "content": system}, {"role": "user", "content": body["prompt"]}]
    usage, info = {}, {"model": None, "provider": None, "synthetic": False}
    outcome, failure, text = "failed", None, ""
    step, repairs = -1, 0
    verified = touched = False
    value, args = None, None

    def _run_is_inactive():
        return s["cancelled"] or s.get("mount_lost")

    def _request_repair(message):
        nonlocal repairs
        if repairs >= REPAIR_LIMIT:
            return False
        repairs += 1
        messages.append({"role": "user", "content": f"Repair {repairs}/{REPAIR_LIMIT}: {message}"})
        emit(s, "repair", {"step": step, "attempt": repairs})
        return True

    def _request_decision():
        """Request and validate the next decision, handling the selected harness policy."""
        nonlocal step, value, args, outcome, text, failure, info, verified
        if _run_is_inactive():
            return "stop"
        step += 1
        if step >= STEP_LIMIT:
            failure = {"type": "step_limit", "message": f"{STEP_LIMIT} model decisions exhausted"}
            return "stop"
        if time.monotonic() - started > 300:
            failure = {"type": "timeout", "message": "run exceeded 300 seconds"}
            remote(SANDBOX + f"/v0/sessions/{sid}/cancel", "POST", {})
            return "stop"
        request = {"messages": messages, "step": step}
        if replay:
            request["replay"] = body["replay"]
        try:
            response = remote(LLM + "/v0/decision", "POST", request)
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {}
            code = (detail.get("error") or {}).get("code")
            if structured and code in {"provider_decision_invalid", "provider_response_json"} and _request_repair(
                "The previous decision could not be parsed. Return exactly one decision object with valid JSON tool arguments."
            ):
                return "model"
            raise
        if _run_is_inactive():
            return "stop"
        value = response["decision"]
        info = {k: response.get(k) for k in ("model", "provider", "synthetic")}
        for key, count in response.get("usage", {}).items():
            if isinstance(count, (int, float)):
                usage[key] = usage.get(key, 0) + count
        emit(s, "model", {"step": step, "harness": implementation, **info})
        try:
            args = decision(value)
            if structured and value["kind"] == "tool":
                validate_tool_args(value["tool"], args)
        except (ValueError, ValidationError) as exc:
            if structured and _request_repair(f"Invalid arguments: {str(exc).splitlines()[0][:240]}"):
                return "model"
            raise
        messages.append({"role": "assistant", "content": json.dumps(value)})
        if value["kind"] == "tool":
            return "tool"
        if structured and touched and not verified and step < STEP_LIMIT - 2:
            verified = True
            messages.append({"role": "user", "content": "Before finalizing, verify the output artifact contents or the final command exit code. Use a tool to check if needed, then give your final answer."})
            emit(s, "verify", {"step": step})
            return "model"
        text, outcome = value["text"], "completed"
        return "stop"

    def _dispatch_tool():
        """Execute one tool through the sandbox manager and feed its observation back to the model."""
        nonlocal failure, touched
        if _run_is_inactive():
            return "stop"
        tool = value["tool"]
        result = remote(SANDBOX + f"/v0/sessions/{sid}/exec", "POST", {
            "request_id": f"{op['request_id']}-{step}", "tool": tool, "args": args, "timeout": 30,
        })
        if _run_is_inactive():
            return "stop"
        touched |= tool in {"write", "exec"}
        observation = result.get("result", {})
        problem = observation.get("error") or {}
        detail = tool_preview(args, observation) if body.get("event_details") else None
        emit(s, "tool", {"step": step, "tool": tool, "error_type": problem.get("type"),
                         "exit_code": observation.get("exit_code")}, detail)
        messages.append({"role": "user", "content": "Tool observation: " + json.dumps(
            compact(observation) if structured else observation
        )})
        if problem.get("type") in {"timeout", "sandbox", "output_limit"}:
            failure = problem
            return "stop"
        if structured and problem and not _request_repair(f"Tool {tool} failed. Correct the call. {str(problem.get('message', ''))[:240]}"):
            failure = problem
            return "stop"
        return "model"

    try:
        if implementation == LANGGRAPH:
            run_langgraph(_request_decision, _dispatch_tool)
        else:
            route = "model"
            while route != "stop":
                route = _request_decision() if route == "model" else _dispatch_tool()
        if _run_is_inactive():
            return
    except HTTPException as exc:
        detail = exc.detail
        while isinstance(detail, dict) and "detail" in detail:
            detail = detail["detail"]
        failure = detail.get("error") if isinstance(detail, dict) else None
        if not isinstance(failure, dict):
            failure = {"type": "transport" if exc.status_code == 502 else "sandbox", "message": "upstream operation failed; inspect status before retry"}
    except Exception:
        failure = {"type": "model", "message": "invalid model decision", "code": "harness_decision_invalid"}
    finish(s, op, {"outcome": outcome, "text": text, "error": failure, "usage": usage,
                   "harness": implementation, "seconds": round(time.monotonic() - started, 3), **info})

@app.post("/v0/sessions/{sid}/runs")
def run(sid: str, body: dict, x_owner: str = Header(default="")):
    """Start a background run or return the existing operation for the same request ID."""
    validate_payload("client-server", "run", body)
    s = owned(sid, x_owner)
    rid, prompt = body.get("request_id", ""), body.get("prompt", "")
    if not isinstance(rid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,60}", rid) or not isinstance(prompt, str) or not 1 <= len(prompt) <= 20000:
        raise ValueError("valid request_id and bounded prompt required")
    if "replay" in body:
        if not isinstance(body["replay"], list) or len(body["replay"]) > 40:
            raise ValueError("replay must contain at most 40 decisions")
        for value in body["replay"]:
            decision(value)
    fingerprint = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    with lock:
        if rid in s["operations"]:
            op = s["operations"][rid]
            if op["fingerprint"] != fingerprint:
                raise HTTPException(409, "request_id conflict")
            return {k: v for k, v in op.items() if k != "fingerprint"}
        if s["released"] or s["cancelled"] or s.get("closing") or any(o["state"] == "running" for o in s["operations"].values()):
            raise HTTPException(409, "session released, cancelled or busy")
        if s.get("mount") and not s["mount_attached"]:
            raise HTTPException(409, "workspace mount is not attached")
        op = {"version": "0", "request_id": rid, "state": "running", "fingerprint": fingerprint}
        s["operations"][rid] = op
        s["result"] = None
        try:
            emit(s, "started", {"request_id": rid}, op=op)
        except Exception:
            del s["operations"][rid]
            raise
        threading.Thread(target=agent_loop, args=(sid, s, op, body), daemon=True).start()
    return {k: v for k, v in op.items() if k != "fingerprint"}


@app.get("/v0/sessions/{sid}/operations/{rid}")
def operation(sid: str, rid: str, x_owner: str = Header(default="")):
    """Read the recorded state and result of a request."""
    op = owned(sid, x_owner)["operations"].get(rid)
    if not op:
        raise HTTPException(404, "unknown operation")
    return {k: v for k, v in op.items() if k != "fingerprint"}


@app.get("/v0/sessions/{sid}/result")
def result(sid: str, x_owner: str = Header(default="")):
    """Return the session's terminal result or its running status."""
    s = owned(sid, x_owner)
    return s["result"] or {"version": "0", "outcome": "running"}


@app.get("/v0/sessions/{sid}/trace")
def trace(sid: str, x_owner: str = Header(default="")):
    """Read the ordered trace without live tool previews."""
    return {"version": "0", "events": list(owned(sid, x_owner)["events"])}


@app.get("/v0/sessions/{sid}/events")
def events(sid: str, after: int = 0, last_event_id: str = Header(default=""), x_owner: str = Header(default=""), details: bool = False):
    """Stream session events from the client's cursor until completion or the stream deadline."""
    s = owned(sid, x_owner)
    cursor = int(last_event_id) if last_event_id else after
    if cursor < 0 or cursor > len(s["events"]):
        raise ValueError("invalid event cursor")
    def stream():
        nonlocal cursor
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            with lock:
                pending = list(s["events"][cursor:])
                if details:
                    previews = s.get("event_details", {})
                    pending = [
                        {**event, "data": {**event["data"], **previews[event["id"]]}}
                        if event["id"] in previews else event for event in pending
                    ]
                running = any(op["state"] == "running" for op in s["operations"].values())
            for event in pending:
                cursor = event["id"]
                yield f"id: {cursor}\nevent: {event['type']}\ndata: {json.dumps(event)}\n\n"
            if not running:
                return
            time.sleep(0.1)
    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@app.post("/v0/sessions/{sid}/collect")
def collect(sid: str, body: dict, x_owner: str = Header(default="")):
    """Ask the sandbox manager to collect the session's fixture artifacts."""
    validate_payload("client-server", "collect", body)
    if owned(sid, x_owner)["released"]:
        raise HTTPException(409, "session released")
    return remote(SANDBOX + f"/v0/sessions/{sid}/collect", "POST", body)


def retire(sid, s):
    """Persist closure and prune the registries. Called with the registry lock held."""
    persistent = db.enabled()
    if persistent:
        db.save_state({**s, "released": True}, "released")
    s["released"] = True
    s.pop("event_details", None)
    if sessions.get(sid) is not s:
        return
    if persistent:
        expired = [sid]
    else:
        # Refresh the insertion order by closure time. Active sessions are never pruned.
        sessions[sid] = sessions.pop(sid)
        closed = [key for key, entry in sessions.items() if entry["released"]]
        expired = closed[:max(0, len(closed) - CLOSED_SESSION_LIMIT)]
    for key in expired:
        retired = sessions.pop(key)
        provisions.pop(retired.get("provision_key"), None)


@app.post("/v0/sessions/{sid}/cancel")
def cancel(sid: str, x_owner: str = Header(default="")):
    """Stop the active sandbox and publish cancellation to the run's observers."""
    s = owned(sid, x_owner)
    if db.enabled() and s["released"]:
        return {"version": "0", "state": "released"}
    with lock:
        s["cancelled"] = True
    try:
        result = remote(SANDBOX + f"/v0/sessions/{sid}/cancel", "POST", {})
    except Exception:
        for op in s["operations"].values():
            finish(s, op, {"outcome": "failed", "error": {"type": "sandbox", "message": "cancellation removal failed; container status unknown"}, "usage": {}}, force=True)
        raise
    with lock:
        message = "workspace detached" if s.get("mount") else "sandbox removed; tmpfs artifacts lost"
        for op in s["operations"].values():
            finish(s, op, {"outcome": "cancelled", "error": {"type": "cancelled", "message": message}, "usage": {}})
        if s.get("mount"):
            retire(sid, s)
    return result


@app.post("/v0/sessions/{sid}/release")
def release(sid: str, x_owner: str = Header(default="")):
    """Release the workspace and remove closed session state from the active registry."""
    s = owned(sid, x_owner)
    with lock:
        if db.enabled() and s["released"]:
            return {"version": "0", "state": "released"}
        s["closing"] = s.get("closing", 0) + 1
        running = any(op["state"] == "running" for op in s["operations"].values())
    try:
        if running:
            cancel(sid, x_owner)
        response = remote(SANDBOX + f"/v0/sessions/{sid}/release", "POST", {})
        with lock:
            if not s["released"]:
                retire(sid, s)
        return response
    finally:
        with lock:
            s["closing"] -= 1


@app.post("/v0/sessions/{sid}/mount-lost")
def mount_lost(sid: str, x_owner: str = Header(default="")):
    # Gateway requests always carry an owner. This callback is internal.
    """Handle the internal notification that a session's workspace disconnected."""
    if x_owner:
        raise HTTPException(404, "unknown operation")
    with lock:
        s = sessions.get(sid)
        if s and s.get("mount") and not s["cancelled"]:
            s["mount_lost"] = True
            for op in s["operations"].values():
                finish(s, op, {"outcome": "failed", "error": {
                    "type": "sandbox", "message": "workspace tunnel disconnected",
                }, "usage": {}})
            retire(sid, s)
    return {"version": "0", "state": "released"}
