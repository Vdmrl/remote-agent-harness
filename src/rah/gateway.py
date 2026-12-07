import os
from contextlib import asynccontextmanager

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from rah import db
from rah.common import app_for, headers, remote, validate_payload

HARNESS = os.environ.get("HARNESS_URL", "http://harness:8000")


@asynccontextmanager
async def lifespan(_app):
    if db.enabled():
        db.initialize()
    yield


app = app_for("gateway", lifespan=lifespan)


def account_credentials(body):
    validate_payload("client-server", "credentials", body)
    if not db.enabled():
        raise HTTPException(503, "database authentication unavailable")
    return body["username"], body["password"]


@app.post("/v0/auth/register", status_code=201)
def register(body: dict):
    user = db.register(*account_credentials(body))
    if user is None:
        raise HTTPException(409, "username already registered")
    return {"version": "0", "id": str(user["id"]), "username": user["username"]}


@app.post("/v0/auth/login")
def login(body: dict):
    token = db.login(*account_credentials(body))
    if token is None:
        raise HTTPException(401, "invalid credentials")
    return JSONResponse({"version": "0", **token}, headers={"Cache-Control": "no-store"})


@app.get("/v0/auth/me")
def me(request: Request):
    user = request.state.user
    return {"version": "0", "id": request.state.owner, "username": user["username"] if user else None,
            "auth": "account" if user else "static"}


@app.post("/v0/auth/logout")
def logout(request: Request):
    if request.state.user is None:
        raise HTTPException(400, "logout requires an account token")
    db.logout(request.state.token)
    return {"version": "0", "status": "revoked"}


@app.api_route("/v0/{path:path}", methods=["GET", "POST"])
async def forward(path: str, request: Request):
    url = HARNESS + "/v0/" + path
    if request.url.query:
        url += "?" + request.url.query
    owner = request.state.owner
    if request.method == "GET" and path.endswith("/events"):
        outgoing = headers(owner)
        if request.headers.get("last-event-id"):
            outgoing["Last-Event-ID"] = request.headers["last-event-id"]
        def stream():
            try:
                with httpx.stream("GET", url, headers=outgoing, timeout=40) as response:
                    if response.is_error:
                        yield 'event: error\ndata: {"error":"event stream rejected"}\n\n'
                        return
                    yield from response.iter_text()
            except httpx.HTTPError:
                yield 'event: error\ndata: {"error":"transport; reconnect after cursor"}\n\n'
        return StreamingResponse(stream(), media_type="text/event-stream")
    body = await request.json() if request.method == "POST" and await request.body() else None
    # Blocking upstream I/O belongs in a worker thread so cancel can arrive concurrently.
    from starlette.concurrency import run_in_threadpool
    return await run_in_threadpool(remote, url, request.method, body, owner)
