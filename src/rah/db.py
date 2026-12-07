"""PostgreSQL storage for accounts and durable harness state."""

import hashlib
import hmac
import os
import secrets
from datetime import UTC, datetime, timedelta

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

TOKEN_TTL = timedelta(hours=8)
PASSWORD_ITERATIONS = 600_000
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id uuid PRIMARY KEY,
    username text UNIQUE NOT NULL,
    password_hash text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS auth_tokens (
    token_hash text PRIMARY KEY,
    user_id uuid NOT NULL REFERENCES users(id),
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS sessions (
    session_id text PRIMARY KEY,
    owner_id text NOT NULL,
    harness_name text NOT NULL,
    model_name text,
    workspace_mode text NOT NULL,
    mount_mode text,
    network_profile text NOT NULL,
    state text NOT NULL,
    provision_request_id text,
    request_hash text NOT NULL,
    terminal_result jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    released_at timestamptz,
    UNIQUE (owner_id, provision_request_id)
);
CREATE TABLE IF NOT EXISTS idempotency_keys (
    session_id text NOT NULL REFERENCES sessions(session_id),
    request_id text NOT NULL,
    request_hash text NOT NULL,
    status_code integer NOT NULL,
    response_json jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (session_id, request_id)
);
CREATE TABLE IF NOT EXISTS trace_events (
    session_id text NOT NULL REFERENCES sessions(session_id),
    event_id integer NOT NULL,
    event_type text NOT NULL,
    payload_json jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (session_id, event_id)
);
"""


def enabled():
    """Report whether durable storage is configured for this service."""
    return bool(os.environ.get("DATABASE_URL"))


def connect():
    """Open a PostgreSQL connection with bounded connection and query times."""
    return psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5,
                           options="-c statement_timeout=5000", row_factory=dict_row)


def initialize():
    """Create the storage tables under a transaction lock shared by service startups."""
    with connect() as conn:
        # Gateway and Harness may initialize the same database concurrently.
        conn.execute("SELECT pg_advisory_xact_lock(922132)")
        conn.execute(SCHEMA)


def password_hash(password, salt=None):
    """Derive a salted password hash in the format stored for user accounts."""
    salt = salt if salt is not None else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PASSWORD_ITERATIONS)
    return salt.hex() + ":" + digest.hex()


def token_hash(token):
    """Derive the digest stored for a bearer token."""
    return hashlib.sha256(token.encode()).hexdigest()


def register(username, password):
    """Create an account and return its public identity if the username is available."""
    user_id = secrets.token_hex(16)
    hashed = password_hash(password)
    with connect() as conn:
        return conn.execute(
            """INSERT INTO users (id, username, password_hash) VALUES (%s, %s, %s)
               ON CONFLICT (username) DO NOTHING RETURNING id, username""",
            (user_id, username, hashed),
        ).fetchone()


def login(username, password):
    """Verify credentials and issue a bearer token whose digest is stored with an expiry."""
    with connect() as conn:
        user = conn.execute("SELECT * FROM users WHERE username = %s", (username,)).fetchone()
        stored = user["password_hash"] if user else "00" * 16 + ":" + "00" * 32
        calculated = password_hash(password, bytes.fromhex(stored.split(":")[0]))
        if not hmac.compare_digest(stored, calculated) or user is None:
            return None
        token = secrets.token_urlsafe(32)
        expires = datetime.now(UTC) + TOKEN_TTL
        conn.execute("INSERT INTO auth_tokens (token_hash, user_id, expires_at) VALUES (%s, %s, %s)",
                     (token_hash(token), user["id"], expires))
        return {"token": token, "expires_at": expires.isoformat()}


def authenticated_user(token):
    """Resolve an unexpired, unrevoked bearer token to its account."""
    with connect() as conn:
        return conn.execute(
            """SELECT users.id, users.username FROM auth_tokens
               JOIN users ON users.id = auth_tokens.user_id
               WHERE token_hash = %s AND revoked_at IS NULL AND expires_at > now()""",
            (token_hash(token),),
        ).fetchone()


def logout(token):
    """Revoke the bearer token by updating its stored digest record."""
    with connect() as conn:
        conn.execute("UPDATE auth_tokens SET revoked_at = now() WHERE token_hash = %s AND revoked_at IS NULL",
                     (token_hash(token),))


def reserve_session(sid, owner, harness, model, workspace, rid, fingerprint):
    """Reserve an active-session slot or return the existing idempotent reservation."""
    with connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(922133)")
        if rid:
            prior = conn.execute(
                "SELECT session_id, request_hash FROM sessions WHERE owner_id=%s AND provision_request_id=%s",
                (owner, rid),
            ).fetchone()
            if prior:
                return prior["session_id"], prior["request_hash"]
        if conn.execute("SELECT count(*) AS total FROM sessions WHERE released_at IS NULL").fetchone()["total"] >= 128:
            return None
        conn.execute(
            """INSERT INTO sessions (session_id, owner_id, harness_name, model_name, workspace_mode,
               mount_mode, network_profile, state, provision_request_id, request_hash)
               VALUES (%s,%s,%s,%s,%s,%s,%s,'provisioning',%s,%s)""",
            (sid, owner, harness, model, workspace.get("workspace_mode", "seed"), workspace.get("mount_mode"),
             workspace.get("network_profile", "none"), rid, fingerprint),
        )
        return sid, fingerprint


def save_state(s, state, conn=None):
    """Persist the session lifecycle state and its latest terminal result."""
    if conn is None:
        with connect() as connection:
            save_state(s, state, connection)
        return
    result = s["result"]
    conn.execute(
        """UPDATE sessions SET state=%s, terminal_result=%s, model_name=COALESCE(%s,model_name),
           released_at=CASE WHEN %s THEN COALESCE(released_at,now()) ELSE released_at END WHERE session_id=%s""",
        (state, Jsonb(result), (result or {}).get("model"), s["released"], s["sid"]),
    )


def save_event(s, event, op=None):
    """Store a trace event and its associated operation update in one transaction."""
    with connect() as conn:
        conn.execute("INSERT INTO trace_events (session_id,event_id,event_type,payload_json) VALUES (%s,%s,%s,%s)",
                     (s["sid"], event["id"], event["type"], Jsonb(event["data"])))
        if op:
            conn.execute(
                """INSERT INTO idempotency_keys (session_id,request_id,request_hash,status_code,response_json)
                   VALUES (%s,%s,%s,200,%s) ON CONFLICT (session_id,request_id)
                   DO UPDATE SET response_json=excluded.response_json""",
                (s["sid"], op["request_id"], op["fingerprint"],
                 Jsonb({key: value for key, value in op.items() if key != "fingerprint"})),
            )
        if s["released"]:
            state = "released"
        elif event["type"] == "started":
            state = "running"
        elif event["type"] == "result":
            state = "ready"
        else:
            return
        save_state(s, state, conn)


def load_session(sid):
    """Restore the session, idempotency records, and ordered trace from PostgreSQL."""
    with connect() as conn:
        row = conn.execute("SELECT * FROM sessions WHERE session_id=%s", (sid,)).fetchone()
        if not row:
            return None
        operation_rows = conn.execute(
            "SELECT request_id,request_hash,response_json FROM idempotency_keys WHERE session_id=%s", (sid,),
        ).fetchall()
        event_rows = conn.execute(
            "SELECT event_id,event_type,payload_json FROM trace_events WHERE session_id=%s ORDER BY event_id", (sid,),
        ).fetchall()
    return {
        "sid": sid, "owner": row["owner_id"], "fingerprint": row["request_hash"],
        "harness": row["harness_name"], "result": row["terminal_result"],
        "released": row["released_at"] is not None,
        "cancelled": False, "provisioned": row["state"] != "provisioning",
        "operations": {
            entry["request_id"]: {**entry["response_json"], "fingerprint": entry["request_hash"]}
            for entry in operation_rows
        },
        "events": [
            {"version": "0", "id": event["event_id"], "type": event["event_type"], "data": event["payload_json"]}
            for event in event_rows
        ],
        "workspace_mode": row["workspace_mode"],
    }


def interrupted_sessions():
    """List unreleased sessions that need startup reconciliation."""
    with connect() as conn:
        return [r["session_id"] for r in conn.execute(
            "SELECT session_id FROM sessions WHERE released_at IS NULL"
        )]
