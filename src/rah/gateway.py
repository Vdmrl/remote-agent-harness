"""Authenticate clients and forward versioned session traffic to the harness."""

import os
from contextlib import asynccontextmanager

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool

from rah import db
from rah.common import app_for, headers, remote, validate_payload

HARNESS = os.environ.get("HARNESS_URL", "http://harness:8000")


@asynccontextmanager
async def lifespan(_app):
    """Initialize account storage before the gateway accepts requests."""
    if db.enabled():
        db.initialize()
    yield


app = app_for("gateway", lifespan=lifespan)


def account_credentials(body):
    """Validate an account request and require configured account storage."""
    validate_payload("client-server", "credentials", body)
    if not db.enabled():
        raise HTTPException(503, "database authentication unavailable")
    return body["username"], body["password"]


def _relay_events(url, outgoing_headers):
    """Preserve the upstream SSE stream and its reconnect error events."""
    try:
        with httpx.stream("GET", url, headers=outgoing_headers, timeout=40) as response:
            if response.is_error:
                yield 'event: error\ndata: {"error":"event stream rejected"}\n\n'
                return
            yield from response.iter_text()
    except httpx.HTTPError:
        yield 'event: error\ndata: {"error":"transport; reconnect after cursor"}\n\n'


@app.post("/v0/auth/register", status_code=201)
def register(body: dict):
    """Create an account or signal that its username is already taken."""
    user = db.register(*account_credentials(body))
    if user is None:
        raise HTTPException(409, "username already registered")
    return {"version": "0", "id": str(user["id"]), "username": user["username"]}


@app.post("/v0/auth/login")
def login(body: dict):
    """Exchange valid credentials for an expiring bearer token."""
    token = db.login(*account_credentials(body))
    if token is None:
        raise HTTPException(401, "invalid credentials")
    return JSONResponse({"version": "0", **token}, headers={"Cache-Control": "no-store"})


@app.get("/v0/auth/me")
def me(request: Request):
    """Return the identity associated with the authenticated request."""
    user = request.state.user
    return {"version": "0", "id": request.state.owner, "username": user["username"] if user else None,
            "auth": "account" if user else "static"}


@app.post("/v0/auth/logout")
def logout(request: Request):
    """Revoke the current account token."""
    if request.state.user is None:
        raise HTTPException(400, "logout requires an account token")
    db.logout(request.state.token)
    return {"version": "0", "status": "revoked"}


@app.api_route("/v0/{path:path}", methods=["GET", "POST"])
async def forward(path: str, request: Request):
    """Forward authenticated session calls and relay event streams to the client."""
    url = HARNESS + "/v0/" + path
    if request.url.query:
        url += "?" + request.url.query
    owner = request.state.owner
    if request.method == "GET" and path.endswith("/events"):
        outgoing = headers(owner)
        if request.headers.get("last-event-id"):
            outgoing["Last-Event-ID"] = request.headers["last-event-id"]
        return StreamingResponse(_relay_events(url, outgoing), media_type="text/event-stream")
    body = await request.json() if request.method == "POST" and await request.body() else None
    # Blocking upstream I/O belongs in a worker thread so cancel can arrive concurrently.
    return await run_in_threadpool(remote, url, request.method, body, owner)
