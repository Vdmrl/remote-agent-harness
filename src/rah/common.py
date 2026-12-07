"""Shared wire validation, authentication, and bounded HTTP transport."""
import hashlib
import json
import os
import secrets
from functools import lru_cache
from pathlib import Path, PurePosixPath

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from jsonschema import Draft202012Validator, ValidationError
from starlette.concurrency import run_in_threadpool

VERSION = "0"
MAX_FILES = 512
MAX_BYTES = 2 * 1024 * 1024
MAX_BODY = 6 * 1024 * 1024
MAX_OUTPUT = 128 * 1024
DIAGNOSTIC_CODES = frozenset({
    "provider_http_error", "provider_transport", "provider_response_json",
    "provider_response_limit", "provider_decision_invalid", "harness_decision_invalid",
    "upstream_transport",
})


def error(kind, message, code=None):
    """Build the versioned error envelope used across services."""
    result = {"version": VERSION, "error": {"type": kind, "message": message}}
    if isinstance(code, str) and code in DIAGNOSTIC_CODES:
        result["error"]["code"] = code
    return result


def path_ok(value):
    """Validate a workspace-relative POSIX path before passing it across a service boundary."""
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise ValueError("path must be relative POSIX path")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or value == "." or path.as_posix() != value or len(value) > 240:
        raise ValueError("path escapes /work or is too long")
    return value


@lru_cache
def wire_schema(name):
    """Load and cache a versioned schema from the package or repository."""
    root = Path(__file__).with_name("schemas")
    if not root.exists():
        root = Path(__file__).resolve().parents[2] / "contracts"
    return json.loads((root / f"{name}.v0.schema.json").read_text(encoding="utf-8"))


def validate_payload(name, kind, body):
    """Validate a request against its operation definition in a wire schema."""
    schema = wire_schema(name)
    Draft202012Validator({**schema, "$ref": f"#/$defs/{kind}"}).validate(body)


def app_for(role, *, lifespan=None):
    """Build a service app with shared authentication, request limits, and error responses."""
    app = FastAPI(title=f"remote-agent-harness {role}", version="0.1.0", lifespan=lifespan)
    token = os.environ.get("RAH_TOKEN", "")
    if not token:
        raise RuntimeError("RAH_TOKEN must be set")

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        """Authenticate the caller and enforce the wire version and request size."""
        if request.url.path == "/health":
            return await call_next(request)
        supplied = request.headers.get("authorization", "").removeprefix("Bearer ")
        public = role == "gateway" and request.method == "POST" and request.url.path in {
            "/v0/auth/register", "/v0/auth/login",
        }
        allowed = os.environ.get("CLIENT_TOKENS", token).split(",") if role == "gateway" else [token]
        static = any(secrets.compare_digest(supplied, x.strip()) for x in allowed if x.strip())
        user = None
        if not public and not static and role == "gateway" and supplied and len(supplied) <= 256:
            from rah import db

            if db.enabled():
                user = await run_in_threadpool(db.authenticated_user, supplied)
        if not public and not static and user is None:
            return JSONResponse(error("auth", "unauthorized"), status_code=401)
        if request.headers.get("x-schema-version") != VERSION:
            return JSONResponse(error("version", "X-Schema-Version must be 0"), status_code=400)
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > MAX_BODY:
                return JSONResponse(error("validation", "request too large"), status_code=413)
        request._body = bytes(body)
        request.state.owner = str(user["id"]) if user else hashlib.sha256(supplied.encode()).hexdigest()
        request.state.user = user
        request.state.token = supplied
        return await call_next(request)

    @app.get("/health")
    def health():
        """Return the service's configured readiness signal."""
        if getattr(app.state, "health", None):
            app.state.health()
        return {"version": VERSION, "status": "ok", "service": role}

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        return JSONResponse(error("validation", str(exc)), status_code=400)

    @app.exception_handler(ValidationError)
    async def invalid_schema(request, exc):
        return JSONResponse(error("validation", "request does not match v0 schema"), status_code=400)

    return app


def headers(owner=None):
    """Build HTTP headers for an authenticated request between services."""
    result = {"Authorization": "Bearer " + os.environ["RAH_TOKEN"], "X-Schema-Version": VERSION}
    if owner:
        result["X-Owner"] = owner
    return result


def remote(url, method="GET", body=None, owner=None, timeout=130):
    """Send a bounded JSON request between services. Mutations are never retried here."""
    try:
        with httpx.stream(method, url, json=body, headers=headers(owner), timeout=timeout) as response:
            data = bytearray()
            for chunk in response.iter_bytes():
                data.extend(chunk)
                if len(data) > MAX_BODY:
                    raise ValueError("upstream response too large")
            result = json.loads(data)
            if response.is_error:
                raise HTTPException(response.status_code, result)
            return result
    except (httpx.HTTPError, json.JSONDecodeError) as exc:
        raise HTTPException(502, error("transport", "upstream unavailable; query operation status before retry", "upstream_transport")) from exc
