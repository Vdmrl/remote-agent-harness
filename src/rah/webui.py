"""Loopback-only browser client. The local process owns the reverse SSH tunnel."""

import asyncio
import ipaddress
import os
import secrets
import threading
import time
import webbrowser
from contextlib import asynccontextmanager, suppress
from hmac import compare_digest
from pathlib import Path
from typing import Literal

import asyncssh
import httpx
import uvicorn
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from rah.client import Client

STATIC = Path(__file__).with_name("webui_static")


def loopback(host):
    """Recognize hosts allowed for the local browser backend."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host or "").is_loopback
    except ValueError:
        return False


class Connection(BaseModel):
    """Describe a gateway connection using a client token."""

    server: str = Field(min_length=1, max_length=2048)
    token: str = Field(min_length=1, max_length=2048)


class Account(BaseModel):
    """Describe a gateway account sign-in or registration request."""

    server: str = Field(min_length=1, max_length=2048)
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=12, max_length=128)
    create_account: bool = False


class MountFolder(BaseModel):
    """Describe the local folder and requested mount mode."""

    path: str = Field(min_length=1, max_length=4096)
    mode: Literal["ro", "rw"]


class Prompt(BaseModel):
    """Carry the prompt submitted by the browser."""

    text: str = Field(min_length=1, max_length=20000)


class LocalSession:
    """Own the local browser session, upstream client, and optional mount."""

    def __init__(self):
        self.lock = asyncio.Lock()
        self.client = None
        self.username = None
        self.sid = None
        self.mount_context = None
        self.tunnel = None
        self.folder = None
        self.mode = None
        self.run = None
        self.outcome = None
        self.last_result = None
        self.last_seen = time.monotonic()

    def state(self):
        """Expose the current connection and workspace status to the browser."""
        return {
            "connected": self.client is not None, "session_id": self.sid,
            "folder": self.folder, "mount_mode": self.mode,
            "tunnel": ("closed" if self.tunnel.is_closed() else "active") if self.tunnel else "unmounted",
            "run_id": self.run, "outcome": self.outcome,
            "username": self.username,
        }

    def require_client(self):
        """Return the connected client or report that a connection is needed."""
        if self.client is None:
            raise HTTPException(409, "Connect to a server first.")
        return self.client

    def require_idle(self):
        """Guard connection and workspace changes while a run is active."""
        if self.run:
            raise HTTPException(409, "Cancel or finish the current run first.")

    async def close_workspace(self):
        """Release and clear the current workspace."""
        context, sid = self.mount_context, self.sid
        self.mount_context = self.sid = self.tunnel = self.folder = self.mode = self.run = self.outcome = None
        self.last_result = None
        if context is not None:
            await context.__aexit__(None, None, None)
        elif sid is not None:
            await asyncio.to_thread(self.client.release, sid)

    async def disconnect(self, idle_seconds=None, *, revoke=False):
        """Close the active workspace and client, optionally revoking the account token."""
        async with self.lock:
            if idle_seconds is not None and time.monotonic() - self.last_seen < idle_seconds:
                return
            if self.client is not None:
                try:
                    await self.close_workspace()
                finally:
                    try:
                        if revoke and self.username is not None:
                            await asyncio.to_thread(self.client.logout)
                    finally:
                        await asyncio.to_thread(self.client.close)
                        self.client = self.username = None


def create_app(server="http://localhost:8080", token="", *, idle_seconds=120):
    """Build the loopback backend that serves the UI and relays gateway operations."""
    session = LocalSession()
    browser_key = secrets.token_urlsafe(32)
    unload_path = "/local/pagehide"

    async def reap_idle_session():
        while True:
            await asyncio.sleep(min(15, idle_seconds / 2))
            with suppress(asyncssh.Error, httpx.HTTPError, OSError, ValueError):
                await session.disconnect(idle_seconds)

    @asynccontextmanager
    async def lifespan(app):
        reaper = asyncio.create_task(reap_idle_session())
        try:
            yield
        finally:
            reaper.cancel()
            with suppress(asyncio.CancelledError):
                await reaper
            with suppress(asyncssh.Error, httpx.HTTPError, OSError, ValueError):
                await session.disconnect()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # The browser can enumerate user files and open outbound connections.
        try:
            local = loopback(request.url.hostname) and request.client and loopback(request.client.host)
        except ValueError:
            local = False
        origin = request.headers.get("origin")
        if not local or request.headers.get("sec-fetch-site") == "cross-site" or (
            origin and origin != f"{request.url.scheme}://{request.url.netloc}"
        ):
            return JSONResponse({"detail": "Only local browser requests are allowed."}, status_code=403)
        authenticated = request.url.path.startswith("/local/") and request.url.path != unload_path
        if authenticated:
            if not compare_digest(request.headers.get("x-rah-ui", "").encode(), browser_key.encode()):
                return JSONResponse({"detail": "Invalid local UI session."}, status_code=403)
            session.last_seen = time.monotonic()
        response = await call_next(request)
        if authenticated:
            session.last_seen = time.monotonic()
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        )
        return response

    @app.exception_handler(httpx.HTTPStatusError)
    async def rejected(request, exc):
        status = exc.response.status_code
        detail = "Server rejected the client token." if status in {401, 403} else f"Server returned HTTP {status}."
        return JSONResponse({"detail": detail}, status_code=status if 400 <= status < 500 else 502)

    @app.exception_handler(httpx.HTTPError)
    async def offline(request, exc):
        return JSONResponse({"detail": "Cannot reach the server. Check its URL and connection."}, status_code=502)

    @app.get("/", response_class=HTMLResponse)
    def index():
        return (STATIC / "index.html").read_text(encoding="utf-8").replace("__RAH_BROWSER_KEY__", browser_key)

    @app.get("/local/settings")
    def settings():
        return {"server": server, "token": token}

    @app.get("/local/state")
    def state():
        return session.state()

    @app.get("/local/dirs")
    def directories(path: str | None = None):
        try:
            folder = Path(path).expanduser().resolve(strict=True) if path else Path.cwd()
            with os.scandir(folder) as entries:
                dirs = [{"name": entry.name, "path": entry.path}
                        for entry in entries if entry.is_dir(follow_symlinks=False)]
        except (OSError, RuntimeError, ValueError):
            raise HTTPException(400, "Cannot open that local directory.") from None
        roots = os.listdrives() if hasattr(os, "listdrives") else list({folder.anchor, Path.home().anchor})
        return {"path": str(folder), "parent": str(folder.parent),
                "directories": sorted(dirs, key=lambda entry: entry["name"].casefold()), "roots": sorted(roots)}

    async def open_connection(body):
        """Authenticate the browser session against the selected gateway."""
        async with session.lock:
            if session.client is not None:
                raise HTTPException(409, "Disconnect the current session first.")
            try:
                url = httpx.URL(body.server.strip())
                if url.scheme not in {"http", "https"} or not url.host or url.userinfo or url.query or url.fragment:
                    raise ValueError("invalid URL")
                client = Client(str(url), body.token if isinstance(body, Connection) else "")
            except (ValueError, httpx.InvalidURL):
                raise HTTPException(400, "Enter a valid HTTP or HTTPS server URL.") from None
            try:
                if isinstance(body, Account):
                    if body.create_account:
                        await asyncio.to_thread(client.register, body.username, body.password)
                    await asyncio.to_thread(client.login, body.username, body.password)
                await asyncio.to_thread(client.connect)
                sid = await asyncio.to_thread(client.provision)
            except BaseException:
                await asyncio.to_thread(client.close)
                raise
            session.client, session.sid = client, sid
            session.username = body.username if isinstance(body, Account) else None
            return session.state()

    @app.post("/local/connect")
    async def connect(body: Connection):
        return await open_connection(body)

    @app.post("/local/account")
    async def account(body: Account):
        return await open_connection(body)

    @app.post("/local/logout")
    async def logout():
        await session.disconnect(revoke=True)
        return session.state()

    @app.post("/local/disconnect")
    async def disconnect():
        await session.disconnect()
        return session.state()

    @app.post(unload_path, status_code=204)
    async def pagehide(request: Request):
        # A same-origin beacon can be delivered after the document is discarded.
        if not compare_digest(await request.body(), browser_key.encode()):
            raise HTTPException(403, "Invalid local UI session.")
        await session.disconnect()

    @app.post("/local/mount")
    async def mount(body: MountFolder):
        async with session.lock:
            client = session.require_client()
            session.require_idle()
            try:
                folder = Path(body.path).expanduser().resolve(strict=True)
                if not folder.is_dir():
                    raise ValueError("not a directory")
            except (OSError, ValueError, RuntimeError):
                raise HTTPException(400, "Choose an accessible local directory.") from None
            await session.close_workspace()
            context = client.mount(folder, body.mode, os.environ.get("RAH_MOUNT_SSH_HOST"))
            try:
                sid, ssh = await context.__aenter__()
            except (asyncssh.Error, OSError, ValueError) as exc:
                raise HTTPException(502, "Could not start the Reverse SFTP tunnel.") from exc
            session.mount_context, session.sid, session.tunnel = context, sid, ssh
            session.folder, session.mode = str(folder), body.mode
            return session.state()

    @app.post("/local/unmount")
    async def unmount():
        async with session.lock:
            session.require_client()
            session.require_idle()
            if session.mount_context is not None:
                await session.close_workspace()
            return session.state()

    @app.post("/local/send")
    async def send(body: Prompt):
        async with session.lock:
            client = session.require_client()
            session.require_idle()
            if not body.text.strip():
                raise HTTPException(400, "Enter a message.")
            if session.tunnel is not None and session.tunnel.is_closed():
                raise HTTPException(409, "Mount the folder again or unmount it before sending.")
            if session.sid is None or session.outcome == "cancelled":
                await session.close_workspace()
                session.sid = await asyncio.to_thread(client.provision)
            run = await asyncio.to_thread(client.send, session.sid, body.text, event_details=True)
            session.run, session.outcome = run["request_id"], "running"
            session.last_result = None
            return session.state()

    @app.post("/local/cancel")
    async def cancel():
        async with session.lock:
            client = session.require_client()
            if session.run is not None:
                await asyncio.to_thread(client.cancel, session.sid)
            return session.state()

    @app.get("/local/result/{rid}")
    async def result(rid: str):
        client, sid = session.require_client(), session.sid
        if session.last_result is not None and session.last_result["request_id"] == rid:
            return session.last_result
        if sid is None or rid != session.run:
            raise HTTPException(404, "This run is no longer active.")
        op = await asyncio.to_thread(client.request, "GET", f"/v0/sessions/{sid}/operations/{rid}")
        if op["state"] == "finished" and (session.sid, session.run) == (sid, rid):
            session.run, session.outcome = None, op["result"]["outcome"]
            session.last_result = op
        return op

    @app.get("/local/events")
    async def events(after: int = 0, last_event_id: str = Header(default="")):
        """Relay gateway events to the browser from the requested cursor."""
        client, sid = session.require_client(), session.sid
        if sid is None:
            raise HTTPException(409, "There is no current session.")
        try:
            cursor = int(last_event_id) if last_event_id else after
            if cursor < 0:
                raise ValueError
        except ValueError:
            raise HTTPException(400, "Invalid event cursor.") from None

        async def stream():
            try:
                async with (
                    httpx.AsyncClient(base_url=client.http.base_url, headers=client.http.headers,
                                      timeout=45) as upstream,
                    upstream.stream(
                        "GET", f"/v0/sessions/{sid}/events",
                        params={"after": cursor, "details": "true"}, headers={"Last-Event-ID": str(cursor)},
                    ) as response,
                ):
                    response.raise_for_status()
                    async for chunk in response.aiter_bytes():
                        yield chunk
            except httpx.HTTPError:
                yield b'event: error\ndata: {"error":"Event stream interrupted."}\n\n'

        return StreamingResponse(stream(), media_type="text/event-stream")

    return app


def launch(server, token, host, port, open_browser=True):
    """Serve the browser backend on loopback and optionally open the UI."""
    if not loopback(host) or not 1 <= port <= 65535:
        raise ValueError("the Web UI requires a loopback host and port 1–65535")
    url = f"http://[{host}]:{port}/" if ":" in host else f"http://{host}:{port}/"
    app = create_app(server, token)
    runner = uvicorn.Server(uvicorn.Config(app, host=host, port=port, proxy_headers=False, access_log=False))
    if open_browser:
        def open_when_ready():
            # Avoid opening an unrelated process when the requested port is occupied.
            for _ in range(100):
                if runner.started:
                    webbrowser.open(url)
                    return
                time.sleep(0.05)
        threading.Thread(target=open_when_ready, daemon=True).start()
    print(f"Web UI: {url}", flush=True)
    runner.run()
