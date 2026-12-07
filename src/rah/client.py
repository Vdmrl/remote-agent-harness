"""Shared HTTP client for CLI and browser sessions."""
import argparse
import asyncio
import base64
import getpass
import json
import os
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import httpx

from rah.agent_variants import HARNESS_NAMES
from rah.common import MAX_BODY, MAX_BYTES, MAX_FILES, path_ok


def seed(folder):
    """Encode a bounded directory as the fixture payload for a seeded workspace."""
    files, total = {}, 0
    root = Path(folder).resolve()
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError("fixture input rejects symlinks")
        if path.is_dir():
            continue
        if not path.is_file():
            raise ValueError("fixture input accepts regular files only")
        with path.open("rb") as source:
            data = source.read(65537)
        total += len(data)
        if len(data) > 65536 or total > MAX_BYTES or len(files) >= MAX_FILES:
            raise ValueError("fixture exceeds file/count/total limits")
        files[path.relative_to(root).as_posix()] = base64.b64encode(data).decode()
    return files


class Client:
    """Share the versioned HTTP session API between the CLI and the local browser backend."""

    def __init__(self, server, token, transport=None):
        headers = {"X-Schema-Version": "0"}
        if token:
            headers["Authorization"] = "Bearer " + token
        self.http = httpx.Client(base_url=server.rstrip("/"), headers=headers, timeout=140, transport=transport)

    def close(self):
        """Close the underlying HTTP transport."""
        self.http.close()

    def request(self, method, path, body=None):
        """Send a JSON request and decode its bounded response."""
        with self.http.stream(method, path, json=body) as response:
            raw = bytearray()
            for chunk in response.iter_bytes():
                raw.extend(chunk)
                if len(raw) > MAX_BODY:
                    raise ValueError("server response too large")
            response.raise_for_status()
            return json.loads(raw)

    def connect(self):
        """Verify that the gateway accepts the client's credentials."""
        return self.request("GET", "/v0/connect")

    def register(self, username, password):
        """Create a gateway account."""
        return self.request("POST", "/v0/auth/register", {"username": username, "password": password})

    def login(self, username, password):
        """Authenticate an account and install its bearer token on this client."""
        result = self.request("POST", "/v0/auth/login", {"username": username, "password": password})
        self.http.headers["Authorization"] = "Bearer " + result["token"]
        return result

    def logout(self):
        """Ask the gateway to revoke the current token."""
        return self.request("POST", "/v0/auth/logout")

    def provision(self, files=None, request_id=None, *, network_profile="none", harness=None):
        """Create a seeded workspace and return its session ID."""
        body = {"files": files or {}, "request_id": request_id or uuid.uuid4().hex}
        if network_profile != "none":
            body["network_profile"] = network_profile
        if harness is not None:
            body["harness"] = harness
        return self.request("POST", "/v0/sessions", body)["session_id"]

    @asynccontextmanager
    async def mount(self, folder, mode, ssh_host=None, *, network_profile="none", harness=None):
        """Manage a reverse SSH workspace and release the session when its context exits."""
        from rah.mount_client import tunnel

        root = Path(folder).resolve(strict=True)
        if not root.is_dir():
            raise ValueError("mount requires a local directory")
        body = {
            "request_id": uuid.uuid4().hex, "workspace_mode": "mount", "mount_mode": mode,
        }
        if network_profile != "none":
            body["network_profile"] = network_profile
        if harness is not None:
            body["harness"] = harness
        ticket = await asyncio.to_thread(self.request, "POST", "/v0/sessions", body)
        sid = ticket["session_id"]
        try:
            async with tunnel(ssh_host or self.http.base_url.host, ticket["mount"], root, mode) as (conn, key):
                await asyncio.to_thread(self.request, "POST", f"/v0/sessions/{sid}/attach",
                                        {"sftp_host_key": key})
                try:
                    yield sid, conn
                finally:
                    await asyncio.to_thread(self.release, sid)
        except BaseException:
            # Also clean up when the outbound SSH handshake or attach failed.
            try:
                await asyncio.to_thread(self.release, sid)
            except Exception:
                pass
            raise

    def send(self, sid, prompt, request_id=None, replay=None, *, event_details=False):
        """Submit a run with a stable request ID."""
        body = {"request_id": request_id or uuid.uuid4().hex, "prompt": prompt}
        if replay is not None:
            body["replay"] = replay
        if event_details:
            body["event_details"] = True
        return self.request("POST", f"/v0/sessions/{sid}/runs", body)

    def wait(self, sid, rid, timeout=450):
        """Poll a run until its terminal result is available."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = self.request("GET", f"/v0/sessions/{sid}/operations/{rid}")
            if result["state"] == "finished":
                return result["result"]
            time.sleep(.2)
        raise TimeoutError("run still active; query status or cancel")

    def events(self, sid, after=0):
        """Yield server events from the requested cursor."""
        with self.http.stream("GET", f"/v0/sessions/{sid}/events", params={"after": after}) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                if len(line) > 65536:
                    raise ValueError("event too large")
                if line.startswith("data: "):
                    yield json.loads(line[6:])

    def collect(self, sid):
        """Decode a bounded set of artifacts from a seeded workspace."""
        envelope = self.request("POST", f"/v0/sessions/{sid}/collect", {"request_id": "collect-" + uuid.uuid4().hex})
        result = envelope.get("result", {})
        if "error" in result:
            raise ValueError("collection failed: " + str(result["error"]))
        files = result["files"]
        if not isinstance(files, dict) or len(files) > MAX_FILES:
            raise ValueError("invalid collection")
        total = 0
        decoded = {}
        for name, value in files.items():
            path_ok(name)
            data = base64.b64decode(value, validate=True)
            total += len(data)
            if len(data) > 65536 or total > MAX_BYTES:
                raise ValueError("collection too large")
            decoded[name] = data
        return decoded

    def download(self, sid, folder):
        """Copy collected artifacts to a local directory."""
        files = self.collect(sid)
        root = Path(folder).resolve()
        root.mkdir(parents=True, exist_ok=True)
        for name, data in files.items():
            target = root / name
            if not target.resolve().is_relative_to(root) or target.is_symlink():
                raise ValueError("download path escapes destination")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        return len(files)

    def cancel(self, sid):
        """Request cancellation of the session's active run."""
        return self.request("POST", f"/v0/sessions/{sid}/cancel", {})

    def release(self, sid):
        """Ask the gateway to release the sandbox workspace."""
        return self.request("POST", f"/v0/sessions/{sid}/release", {})


async def run_mounted(client, args):
    """Keep the CLI mount open, optionally submitting a prompt on the mounted session."""
    async with client.mount(args.mount, args.mount_mode, args.mount_ssh_host,
                            network_profile=args.network_profile, harness=args.harness) as (sid, conn):
        print(json.dumps({"session_id": sid, "workspace_mode": "mount", "mount_mode": args.mount_mode}), flush=True)
        if args.prompt is None:
            await conn.wait_closed()
            return False
        operation = await asyncio.to_thread(client.send, sid, args.prompt)
        result = await asyncio.to_thread(client.wait, sid, operation["request_id"])
        print(json.dumps(result, ensure_ascii=True), flush=True)
        return result["outcome"] != "completed"


def main():
    """Parse the CLI command and dispatch it with a shared HTTP client."""
    parser = argparse.ArgumentParser(description="Remote harness client; --token can be supplied through RAH_CLIENT_TOKEN")
    parser.add_argument("--server", default=os.environ.get("RAH_SERVER", "http://localhost:8080"))
    parser.add_argument("--token", default=os.environ.get("RAH_CLIENT_TOKEN", ""))
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("connect")
    for action in ("register", "login"):
        sub.add_parser(action).add_argument("username")
    sub.add_parser("logout")
    ui = sub.add_parser("ui", help="Start the local browser client")
    ui.add_argument("--host", default="127.0.0.1")
    ui.add_argument("--port", type=int, default=8765)
    ui.add_argument("--no-browser", action="store_true")
    new = sub.add_parser("provision")
    workspace = new.add_mutually_exclusive_group()
    workspace.add_argument("--fixture")
    workspace.add_argument("--mount")
    new.add_argument("--mount-mode", choices=["ro", "rw"], default="ro")
    new.add_argument("--network-profile", choices=["none", "allowlist"], default="none")
    new.add_argument("--harness", choices=HARNESS_NAMES)
    new.add_argument("--mount-ssh-host", default=os.environ.get("RAH_MOUNT_SSH_HOST"))
    new.add_argument("--prompt", help="Run a prompt headlessly in the mounted workspace before release")
    send = sub.add_parser("send")
    send.add_argument("session")
    send.add_argument("prompt")
    send.add_argument("--request-id")
    send.add_argument("--wait", action="store_true")
    for name in ("events", "result", "trace", "cancel", "release", "download", "status"):
        item = sub.add_parser(name)
        item.add_argument("session")
        if name == "events":
            item.add_argument("--after", type=int, default=0)
        if name == "download":
            item.add_argument("folder")
        if name == "status":
            item.add_argument("request_id")
    args = parser.parse_args()
    if args.command == "ui":
        from rah.webui import launch
        try:
            launch(args.server, args.token, args.host, args.port, not args.no_browser)
        except ValueError as exc:
            parser.error(str(exc))
        return
    client = Client(args.server, args.token)
    try:
        if args.command == "connect":
            result = client.connect()
        elif args.command in {"register", "login"}:
            result = getattr(client, args.command)(args.username, getpass.getpass())
        elif args.command == "logout":
            result = client.logout()
        elif args.command == "provision":
            if args.mount:
                try:
                    raise SystemExit(asyncio.run(run_mounted(client, args)))
                except KeyboardInterrupt:
                    return
            if args.prompt is not None:
                parser.error("--prompt requires --mount")
            result = {"session_id": client.provision(seed(args.fixture) if args.fixture else {},
                                                   network_profile=args.network_profile, harness=args.harness)}
        elif args.command == "send":
            result = client.send(args.session, args.prompt, args.request_id)
            if args.wait:
                result = client.wait(args.session, result["request_id"])
        elif args.command == "events":
            for event in client.events(args.session, args.after):
                print(json.dumps(event, ensure_ascii=True))
            return
        elif args.command == "download":
            result = {"files": client.download(args.session, args.folder)}
        elif args.command in {"cancel", "release"}:
            result = getattr(client, args.command)(args.session)
        else:
            suffix = "operations/" + args.request_id if args.command == "status" else args.command
            result = client.request("GET", f"/v0/sessions/{args.session}/{suffix}")
        print(json.dumps(result, ensure_ascii=True))
    finally:
        client.close()


if __name__ == "__main__":
    main()
