"""The only service allowed to access Docker. No host execution fallback."""
import base64
import hashlib
import io
import ipaddress
import json
import os
import re
import tarfile
import threading
from contextlib import asynccontextmanager

import docker
from docker.types import Mount
from fastapi import HTTPException

from rah.common import (
    MAX_BYTES,
    MAX_FILES,
    MAX_OUTPUT,
    app_for,
    path_ok,
    remote,
    validate_payload,
)

sessions = {}
lock = threading.RLock()
harness_epoch = None


def instance_id():
    """Return the deployment label used to isolate sandbox cleanup."""
    return os.environ.get("RAH_INSTANCE_ID") or os.environ.get("COMPOSE_PROJECT_NAME") or "remote-agent-harness"


def engine():
    """Connect to the Docker daemon used by the sandbox manager."""
    return docker.from_env(timeout=30)


def ready():
    """Check that Docker and the worker image are available."""
    client = engine()
    client.ping()
    client.images.get(os.environ.get("SANDBOX_IMAGE", "remote-agent-harness-sandbox:0.1.0"))


def create_container(sid, mount_mode=None, network_profile="none"):
    """Start an isolated worker with the selected workspace and network policy."""
    client = engine()
    name = "rah-" + sid
    tmpfs = {"/tmp": "rw,noexec,nosuid,nodev,size=8m,uid=10001,gid=10001,mode=0700"}
    mounts = []
    if mount_mode:
        source = os.environ.get("MOUNT_ROOT", "/tmp/rah-workspace-mounts").rstrip("/") + "/" + sid
        mounts.append(Mount("/work", source, type="bind", read_only=mount_mode == "ro", propagation="rslave"))
    else:
        tmpfs["/work"] = "rw,noexec,nosuid,nodev,size=16m,uid=10001,gid=10001,mode=0700"
    environment = {"PYTHONDONTWRITEBYTECODE": "1"}
    network = {"network_mode": "none"}
    if network_profile == "allowlist":
        name_or_id = os.environ["SANDBOX_EGRESS_NETWORK"]
        settings = client.networks.get(name_or_id).attrs
        options = settings.get("Options") or {}
        if (settings["Driver"] != "bridge" or not settings["Internal"] or settings["EnableIPv6"] or
                options.get("com.docker.network.bridge.inhibit_ipv4") != "true"):
            raise HTTPException(503, "sandbox egress network is not isolated")
        proxy = f"http://{ipaddress.IPv4Address(os.environ['SANDBOX_EGRESS_PROXY_IP'])}:8000"
        environment.update(dict.fromkeys(("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"), proxy))
        # Custom DNS points back into the worker network namespace, with no listening resolver there.
        network = {"network": name_or_id, "dns": ["127.0.0.1"]}
    try:
        return client.containers.run(os.environ.get("SANDBOX_IMAGE", "remote-agent-harness-sandbox:0.1.0"), detach=True, name=name,
            user="10001:10001", read_only=True, cap_drop=["ALL"], security_opt=["no-new-privileges:true"],
            mem_limit="256m", memswap_limit="256m", nano_cpus=1_000_000_000, pids_limit=64,
            tmpfs=tmpfs, mounts=mounts, **network,
            labels={"rah.sandbox": "true", "rah.instance": instance_id()}, environment=environment)
    except Exception as exc:
        # A create response can time out after Docker created the named container.
        try:
            orphan = client.containers.get(name)
            if orphan.labels.get("rah.instance") == instance_id():
                orphan.remove(force=True)
        except docker.errors.NotFound:
            pass
        except Exception:
            raise HTTPException(502, {"error": {"type": "sandbox", "message": "creation/cleanup outcome unknown; manager restart reaps labeled containers"}}) from exc
        raise HTTPException(502, {"error": {"type": "sandbox", "message": "container creation failed; no command retried"}}) from exc


def fixtures(files):
    """Validate and decode seed files before writing them into the container."""
    if not isinstance(files, dict) or len(files) > MAX_FILES:
        raise ValueError("fixtures must be a bounded mapping of paths to base64")
    archive, size = io.BytesIO(), 0
    with tarfile.open(fileobj=archive, mode="w") as tar:
        for name, content in sorted(files.items()):
            path_ok(name)
            if not isinstance(content, str):
                raise ValueError("file content must be base64")
            try:
                data = base64.b64decode(content, validate=True)
            except Exception as exc:
                raise ValueError("invalid base64") from exc
            size += len(data)
            if len(data) > 65536 or size > MAX_BYTES:
                raise ValueError("fixture too large")
            member = tarfile.TarInfo(name)
            member.size, member.uid, member.gid, member.mode = len(data), 10001, 10001, 0o600
            tar.addfile(member, io.BytesIO(data))
    return archive.getvalue()


def session(sid):
    """Retrieve the manager's state for a known session."""
    if sid not in sessions:
        raise HTTPException(404, "unknown sandbox")
    return sessions[sid]


def mount_request(sid, action="", body=None):
    """Call Mount Manager for a workspace owned by this session."""
    url = os.environ.get("MOUNT_MANAGER_URL", "http://mount-manager:8000") + f"/v0/mounts/{sid}{action}"
    return remote(url, "GET" if body is None else "POST", body, timeout=20)


def destroy(s, release_mount=True):
    """Remove the worker and release its mount while excluding concurrent lifecycle changes."""
    with s["lifecycle"]:
        if s["removed"]:
            return
        s["closing"] = True
        if s["container"] is not None:
            try:
                s["container"].remove(force=True)
            except docker.errors.NotFound:
                pass
        if s.get("mount") and release_mount:
            mount_request(s["mount"]["session_id"], "/release", {})
        if s.get("mount"):
            s["operations"].clear()
        s["removed"] = True


def reap():
    """Remove stale workers owned by this deployment at startup."""
    labels = ["rah.sandbox=true", f"rah.instance={instance_id()}"]
    for container in engine().containers.list(all=True, filters={"label": labels}):
        try:
            container.remove(force=True)
        except docker.errors.NotFound:
            pass
        sid = container.name.removeprefix("rah-")
        if re.fullmatch(r"[a-f0-9]{32}", sid):
            mount_request(sid, "/release", {})


@asynccontextmanager
async def lifespan(_app):
    """Reap old workers on startup and destroy managed workers on shutdown."""
    reap()
    try:
        yield
    finally:
        for value in list(sessions.values()):
            destroy(value)


app = app_for("sandbox-manager", lifespan=lifespan)
app.state.health = ready


@app.post("/v0/reset")
def reset(body: dict):
    """Adopt the new harness epoch and remove workers from older epochs."""
    global harness_epoch
    epoch = body.get("epoch", "")
    if not isinstance(epoch, str) or not re.fullmatch(r"[a-f0-9]{32}", epoch):
        raise ValueError("invalid harness epoch")
    with lock:
        harness_epoch = epoch
        stale = [(sid, value) for sid, value in sessions.items() if value["epoch"] != epoch]
    for sid, value in stale:
        destroy(value)
        with lock:
            sessions.pop(sid, None)
    return {"version": "0", "state": "ready"}


def _seed_worker(state, files):
    """Write fixture files through the Worker in bounded argument batches."""
    # Docker archive upload rejects a read-only rootfs even for a tmpfs target.
    def write_batch(batch):
        response = execute(state, {"tool": "seed", "args": {"files": batch}, "timeout": 15})
        if response.get("error"):
            raise ValueError("fixture worker failed")

    batch = {}
    for name, content in sorted(files.items()):
        if batch and len(json.dumps({**batch, name: content})) > 89000:
            write_batch(batch)
            batch = {}
        batch[name] = content
    if batch:
        write_batch(batch)


@app.post("/v0/sessions")
def provision(body: dict):
    """Reserve a workspace and start the Worker for seed mode or obtain a mount ticket."""
    global harness_epoch
    validate_payload("harness-sandbox", "provision", body)
    archive = fixtures(body.get("files", {}))
    sid = body.get("session_id", "")
    if not re.fullmatch(r"[a-f0-9]{32}", sid):
        raise ValueError("invalid session id")
    mode = body.get("mount_mode") if body.get("workspace_mode") == "mount" else None
    profile = body.get("network_profile", "none")
    epoch = body.get("harness_epoch")
    fingerprint = hashlib.sha256(archive + f"{mode or 'seed'}:{profile}".encode()).hexdigest()
    with lock:
        if epoch is not None:
            if harness_epoch is None:
                # Startup reap removed the previous manager's workers. Adopt the
                # authenticated Harness epoch when the manager alone restarted.
                harness_epoch = epoch
            elif epoch != harness_epoch:
                raise HTTPException(409, "harness epoch expired")
        value = sessions.setdefault(sid, {
            "container": None, "operations": {}, "fingerprint": fingerprint, "epoch": epoch,
            "removed": False, "closing": False, "busy": False, "ready": False,
            "mode": mode, "network_profile": profile, "lifecycle": threading.RLock(),
        })
    with value["lifecycle"]:
        if value["fingerprint"] != fingerprint or value["epoch"] != epoch:
            raise HTTPException(409, "session id reused with different provisioning parameters")
        if value["ready"] or value["closing"]:
            return provision_result(sid, value)
        if mode:
            value["mount"] = mount_request(sid, body={"mount_mode": mode})
            value["ready"] = True
            return provision_result(sid, value)
        value["container"] = create_container(sid, network_profile=profile)
        try:
            _seed_worker(value, body.get("files", {}))
        except Exception as exc:
            destroy(value)
            value.update(container=None, removed=False, closing=False)
            raise HTTPException(502, {"error": {"type": "sandbox", "message": "fixture provisioning failed"}}) from exc
        value["ready"] = True
    return {"version": "0", "session_id": sid}


def provision_result(sid, state):
    """Build the response for a successful or retried workspace provision."""
    result = {"version": "0", "session_id": sid}
    if state.get("mount"):
        result["mount"] = state["mount"]
    return result


@app.post("/v0/sessions/{sid}/attach")
def attach(sid: str, body: dict):
    """Attach the tunnel and verify that the Worker can see the propagated mount."""
    validate_payload("harness-sandbox", "attach", body)
    s = session(sid)
    with s["lifecycle"]:
        if not s.get("mount") or s["closing"]:
            raise HTTPException(409, "mount session unavailable")
        mount_request(sid, "/attach", body)
        if s["container"] is None:
            try:
                s["container"] = create_container(sid, s["mode"], s["network_profile"])
                code, output = s["container"].exec_run(
                    ["python", "-c", (
                        "print(any(l.split()[4] == '/work' and ' - fuse.sshfs ' in l "
                        "for l in open('/proc/self/mountinfo')))"
                    )], user="10001:10001",
                )
                if code or output.strip() != b"True":
                    raise RuntimeError("worker cannot see SSHFS through the propagated bind")
            except Exception as exc:
                destroy(s)
                raise HTTPException(502, "mounted worker unavailable") from exc
    return {"version": "0", "state": "mounted"}


def mount_active(s):
    """Check whether a mounted workspace is still attached."""
    if not s.get("mount"):
        return True
    try:
        return mount_request(s["mount"]["session_id"])["state"] == "mounted"
    except HTTPException:
        return False


def execute(s, body):
    """Run the worker tool and enforce the command deadline and output limit."""
    timeout = body.get("timeout", 30)
    if not isinstance(timeout, (int, float)) or not 0.1 <= timeout <= 120:
        raise ValueError("timeout must be 0.1..120 seconds")
    tool = body.get("tool")
    if tool not in {"list", "read", "write", "exec", "collect", "seed"}:
        raise ValueError("unknown tool")
    payload = base64.b64encode(json.dumps({"tool": tool, "args": body.get("args", {})}).encode()).decode()
    if len(payload) > 120000:
        raise ValueError("tool arguments too large")
    data, failure, done = bytearray(), [], threading.Event()
    api = engine().api
    eid = api.exec_create(s["container"].id, ["python", "-m", "rah.worker", payload], user="10001:10001", workdir="/work")["Id"]

    def consume():
        try:
            for chunk in api.exec_start(eid, stream=True):
                data.extend(chunk)
                if len(data) > (4 * MAX_BYTES if tool == "collect" else MAX_OUTPUT * 2):
                    failure.append("output_limit")
                    break
        except Exception:
            failure.append("sandbox")
        finally:
            done.set()
    threading.Thread(target=consume, daemon=True).start()
    if not done.wait(timeout):
        destroy(s)
        message = "workspace detached" if s.get("mount") else "sandbox removed; tmpfs artifacts lost"
        return {"error": {"type": "timeout", "message": message}}
    if failure:
        if failure[0] == "output_limit":
            destroy(s)
        return {"error": {"type": failure[0], "message": "sandbox stopped or output exceeded bound"}}
    try:
        return json.loads(data)
    except (ValueError, UnicodeError):
        return {"error": {"type": "sandbox", "message": "tool worker failed"}}


@app.post("/v0/sessions/{sid}/exec")
def exec_tool(sid: str, body: dict):
    """Deduplicate a tool request before executing it inside the Worker."""
    validate_payload("harness-sandbox", "exec", body)
    s = session(sid)
    rid = body.get("request_id", "")
    if not isinstance(rid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", rid):
        raise ValueError("invalid request_id")
    fingerprint = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    with lock:
        if rid in s["operations"]:
            op = s["operations"][rid]
            if op["fingerprint"] != fingerprint:
                raise HTTPException(409, "request_id reused with different arguments")
            return {k: v for k, v in op.items() if k != "fingerprint"}
        if s["removed"] or s.get("closing") or not s.get("ready", True) or s["busy"]:
            raise HTTPException(409, "sandbox removed or busy")
        op = {"version": "0", "request_id": rid, "state": "running", "fingerprint": fingerprint}
        s["operations"][rid] = op
        s["busy"] = True
    try:
        if s.get("mount") and (s["container"] is None or not mount_active(s)):
            destroy(s)
            result = {"error": {"type": "sandbox", "message": "workspace tunnel disconnected"}}
        else:
            result = execute(s, body)
            if s.get("mount") and (s["removed"] or not mount_active(s)):
                destroy(s)
                result = {"error": {"type": "sandbox", "message": "workspace tunnel disconnected"}}
    except ValueError as exc:
        result = {"error": {"type": "tool", "message": str(exc)}}
    except Exception:
        result = {"error": {"type": "sandbox", "message": "Docker execution failed"}}
    with lock:
        op.update(state="finished", result=result)
        s["busy"] = False
    return {k: v for k, v in op.items() if k != "fingerprint"}


@app.get("/v0/sessions/{sid}/operations/{rid}")
def operation(sid: str, rid: str):
    """Return the state or result of a previously submitted tool request."""
    op = session(sid)["operations"].get(rid)
    if op is None:
        raise HTTPException(404, "unknown operation")
    return {k: v for k, v in op.items() if k != "fingerprint"}


@app.post("/v0/sessions/{sid}/collect")
def collect(sid: str, body: dict):
    """Collect files from the Worker for a seeded workspace."""
    validate_payload("harness-sandbox", "collect", body)
    if session(sid).get("mount"):
        raise HTTPException(409, "workspace files already reside on the client")
    return exec_tool(sid, {"request_id": body["request_id"], "tool": "collect", "timeout": 15})


@app.post("/v0/sessions/{sid}/cancel")
@app.post("/v0/sessions/{sid}/release")
def release(sid: str):
    """Remove the session's worker and release its workspace resources."""
    s = session(sid)
    destroy(s)
    return {"version": "0", "state": "released", "artifacts_lost": not bool(s.get("mount"))}


@app.post("/v0/sessions/{sid}/mount-lost")
def mount_lost(sid: str):
    """Destroy the worker after a mount disconnect and notify the harness."""
    s = session(sid)
    if s.get("mount"):
        destroy(s, release_mount=False)
        try:
            remote(f"http://harness:8000/v0/sessions/{sid}/mount-lost", "POST", {}, timeout=5)
        except HTTPException:
            # Sandbox and FUSE resources are already closed.
            pass
    return {"version": "0", "state": "released"}
