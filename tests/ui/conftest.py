"""Loopback Gateway and SSH listener for offline browser and CLI testing."""

import asyncio
from contextlib import asynccontextmanager, contextmanager
import json
import socket
import threading
import time
import uuid

import asyncssh
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
import pytest
import uvicorn

from rah.webui import create_app


TOKEN = "ui-mock-client"
HELD_PROMPT = "Wait for cancellation"
INTERRUPTED_PROMPT = "Interrupt the first stream"
FAILED_PROMPT = "Return a failed result"


@contextmanager
def serve(app):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="on", timeout_graceful_shutdown=2))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while thread.is_alive() and not server.started and time.monotonic() < deadline:
                time.sleep(0.02)
            assert server.started
            yield url
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive()


class MockGateway:
    def __init__(self):
        self.sessions = {}
        self.cursors = []
        self.forwards = []
        self.released = []
        self.closed_tunnels = set()
        self.tunnels = {}
        self.key = asyncssh.generate_private_key("ssh-ed25519")

    def app(self):
        gateway = self

        class SSH(asyncssh.SSHServer):
            sid = None

            def connection_made(self, connection):
                self.connection = connection

            def password_auth_supported(self):
                return True

            def validate_password(self, username, password):
                entry = gateway.sessions.get(username)
                if entry and entry.get("token") == password:
                    self.sid = username
                    gateway.tunnels[self.sid] = self.connection
                    return True
                return False

            def server_requested(self, host, port):
                if self.sid and host == "127.0.0.1" and port == 0:
                    gateway.forwards.append(self.sid)
                    return True
                return False

            def connection_lost(self, exc):
                if self.sid:
                    gateway.closed_tunnels.add(self.sid)
                    gateway.tunnels.pop(self.sid, None)

        @asynccontextmanager
        async def lifespan(app):
            async with asyncssh.listen("127.0.0.1", 0, server_factory=SSH, server_host_keys=[self.key],
                                       config=None) as ssh:
                self.ssh_port = ssh.get_port()
                yield

        app = FastAPI(lifespan=lifespan)

        @app.middleware("http")
        async def auth(request, call_next):
            public = request.url.path in {"/v0/auth/register", "/v0/auth/login"}
            if not public and request.headers.get("authorization") != f"Bearer {TOKEN}":
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            assert request.headers["x-schema-version"] == "0"
            return await call_next(request)

        @app.post("/v0/auth/register")
        async def register(body: dict):
            self.account = body
            return {"username": body["username"]}

        @app.post("/v0/auth/login")
        async def login(body: dict):
            assert self.account == body
            return {"token": TOKEN}

        @app.post("/v0/auth/logout")
        async def logout():
            self.account_revoked = True
            return {"status": "revoked"}

        @app.get("/v0/connect")
        async def connect():
            return {"status": "connected"}

        @app.post("/v0/sessions")
        async def provision(body: dict):
            sid = uuid.uuid4().hex
            entry = self.sessions[sid] = {"mode": body.get("mount_mode"), "attached": False}
            response = {"session_id": sid}
            if body.get("workspace_mode") == "mount":
                entry["token"] = uuid.uuid4().hex
                response["mount"] = {"session_id": sid, "token": entry["token"], "port": self.ssh_port,
                                     "host_key": self.key.export_public_key().decode().strip()}
            return response

        @app.post("/v0/sessions/{sid}/attach")
        async def attach(sid: str, body: dict):
            assert sid in self.forwards and asyncssh.import_public_key(body["sftp_host_key"])
            self.sessions[sid]["attached"] = True
            return {"state": "mounted"}

        @app.post("/v0/sessions/{sid}/release")
        async def release(sid: str):
            self.released.append(sid)
            if sid in self.tunnels:
                self.tunnels[sid].close()
            return {"state": "released"}

        @app.post("/v0/sessions/{sid}/runs")
        async def run(sid: str, body: dict):
            entry = self.sessions[sid]
            assert not entry["mode"] or entry["attached"]
            prompt, rid = body["prompt"], body["request_id"]
            outcome = {HELD_PROMPT: "running", FAILED_PROMPT: "failed"}.get(prompt, "completed")
            entry.update(rid=rid, prompt=prompt, detailed=body.get("event_details"),
                         outcome=outcome)
            return {"request_id": rid, "state": "running"}

        @app.post("/v0/sessions/{sid}/cancel")
        async def cancel(sid: str):
            self.sessions[sid]["outcome"] = "cancelled"
            return {"state": "released"}

        @app.get("/v0/sessions/{sid}/operations/{rid}")
        async def operation(sid: str, rid: str):
            entry = self.sessions[sid]
            if entry["rid"] != rid:
                raise HTTPException(404)
            outcome = entry["outcome"]
            if outcome == "running":
                return {"request_id": rid, "state": "running"}
            return {"request_id": rid, "state": "finished", "result": {
                "text": "Workspace checked." if outcome == "completed" else "",
                "outcome": outcome,
                "error": {"type": "sandbox", "message": "Mock workspace is unavailable."} if outcome == "failed" else None,
            }}

        @app.get("/v0/sessions/{sid}/events")
        async def events(sid: str, request: Request, after: int = 0, details: bool = False):
            self.cursors.append((sid, after, request.headers.get("last-event-id")))
            entry = self.sessions[sid]
            if "rid" not in entry:
                return StreamingResponse(iter(()), media_type="text/event-stream")

            async def stream():
                tool = {"tool": "exec", "exit_code": 0}
                if details and entry["detailed"]:
                    tool.update(args={"command": "echo test"}, stdout="test\n", stderr="test warning")
                frames = [
                    ("started", {"request_id": entry["rid"]}),
                    ("model", {"model": "local-mock"}),
                    ("tool", tool),
                ]
                interrupted = entry["prompt"] == INTERRUPTED_PROMPT
                for index, (kind, data) in enumerate(frames, 1):
                    if index > after or interrupted and index == 1:
                        yield sse(index, kind, data)
                        await asyncio.sleep(0.03)
                    if interrupted and after == 0:
                        return
                while entry["outcome"] == "running":
                    await asyncio.sleep(0.03)
                if after < 4:
                    yield sse(4, "result", {"request_id": entry["rid"], "outcome": entry["outcome"]})
            return StreamingResponse(stream(), media_type="text/event-stream")

        return app


def sse(index, kind, data):
    event = {"id": index, "type": kind, "data": data}
    return f"id: {index}\nevent: {kind}\ndata: {json.dumps(event)}\n\n"


@pytest.fixture
def gateway(monkeypatch):
    monkeypatch.delenv("RAH_MOUNT_SSH_HOST", raising=False)
    mock = MockGateway()
    with serve(mock.app()) as url:
        yield mock, url


@pytest.fixture
def webui(gateway):
    mock, server = gateway
    with serve(create_app(server, TOKEN)) as url:
        yield mock, url
