"""Mount SSHFS in the privileged service's namespace, never in the worker."""

import asyncio
import os
import re
import secrets
import tempfile
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from hmac import compare_digest
from pathlib import Path

import asyncssh
import httpx
from fastapi import HTTPException

from rah.common import app_for, headers

ROOT = Path("/mounts")
SSH_PORT = 2222
HOST_KEY = asyncssh.generate_private_key("ssh-ed25519")
mounts = {}


@dataclass
class Workspace:
    """Track a mount ticket, SSH connection, filesystem process, and cleanup state."""

    path: Path
    mode: str
    token: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    connection: asyncssh.SSHServerConnection | None = None
    listener: asyncssh.SSHListener | None = None
    process: asyncio.subprocess.Process | None = None
    expiry: asyncio.TimerHandle | None = None
    ready: bool = False
    closed: bool = False


class ReverseSSH(asyncssh.SSHServer):
    """Accept one authenticated connection and one dynamic loopback forward."""

    def connection_made(self, conn):
        """Keep the SSH connection for the workspace it authenticates."""
        self.conn = conn
        self.workspace = None

    def password_auth_supported(self):
        """Enable token authentication for mount clients."""
        return True

    def validate_password(self, username, password):
        """Bind an unused mount ticket to its SSH connection."""
        entry = mounts.get(username)
        if (entry is None or entry.closed or entry.connection is not None
                or not compare_digest(entry.token.encode(), password.encode())):
            return False
        entry.connection = self.conn
        self.workspace = entry
        return True

    async def server_requested(self, host, port):
        """Open the single reverse listener allowed for a workspace."""
        entry = self.workspace
        if entry is None or entry.closed or entry.listener or host != "127.0.0.1" or port != 0:
            return False
        entry.listener = await self.conn.forward_local_port(host, port, host, port)
        return entry.listener

    def connection_lost(self, exc):
        """Schedule cleanup for the disconnected workspace."""
        if self.workspace is not None:
            sid = self.workspace.path.name
            asyncio.create_task(cleanup(sid, self.workspace))


def is_mounted(path):
    # Workspace names contain hex only and the mount root contains no spaces.
    """Check the daemon's mount table for an SSHFS mount at the workspace path."""
    return any(line.split()[4] == str(path) and " - fuse.sshfs " in line
               for line in Path("/proc/self/mountinfo").read_text().splitlines())


async def unmount(path):
    """Detach SSHFS with bounded retries and remove the empty mount directory."""
    for command in (("fusermount3", "-u", "-z"), ("umount", "-l")):
        if not is_mounted(path):
            break
        proc = await asyncio.create_subprocess_exec(
            *command, str(path), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            await asyncio.wait_for(proc.wait(), timeout=3)
        except TimeoutError:
            proc.kill()
            await proc.wait()
    if is_mounted(path):
        raise RuntimeError("could not detach workspace")
    try:
        path.rmdir()
    except FileNotFoundError:
        pass


async def cleanup(sid, entry, notify=True):
    """Close workspace resources and optionally notify the sandbox manager."""
    async with entry.lock:
        if mounts.get(sid) is not entry:
            return
        entry.closed, entry.ready = True, False
        if entry.expiry:
            entry.expiry.cancel()
        if entry.listener:
            entry.listener.close()
        if entry.connection:
            entry.connection.close()
        if entry.process is not None and entry.process.returncode is None:
            try:
                entry.process.kill()
            except ProcessLookupError:
                pass
            await entry.process.wait()
        await unmount(entry.path)
        mounts.pop(sid)
    if notify:
        async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
            try:
                await client.post(f"http://sandbox-manager:8000/v0/sessions/{sid}/mount-lost", headers=headers())
            except httpx.HTTPError:
                # The sandbox manager checks mount status before and after every operation.
                pass


async def watch_process(sid, entry):
    """Clean up the workspace when its SSHFS process exits."""
    await entry.process.wait()
    await cleanup(sid, entry)


@asynccontextmanager
async def lifespan(app):
    # Fail closed on unsupported daemon paths and clean abandoned mount points.
    """Start the reverse SSH service and clean its mounts on shutdown."""
    root_line = next((line for line in Path("/proc/self/mountinfo").read_text().splitlines()
                      if line.split()[4] == str(ROOT)), "")
    if not any(part.startswith("shared:") for part in root_line.split(" - ")[0].split()[6:]):
        raise RuntimeError("mount root must be a shared Docker bind")
    for path in ROOT.iterdir():
        if re.fullmatch(r"[a-f0-9]{32}", path.name):
            await unmount(path)
    app.state.ssh = await asyncssh.listen(
        "0.0.0.0", SSH_PORT, server_factory=ReverseSSH, server_host_keys=[HOST_KEY],
        config=None, login_timeout=10, keepalive_interval=3, keepalive_count_max=2,
    )
    try:
        yield
    finally:
        app.state.ssh.close()
        await asyncio.gather(*(cleanup(sid, entry, notify=False) for sid, entry in list(mounts.items())))
        await app.state.ssh.wait_closed()


app = app_for("mount-manager", lifespan=lifespan)


@app.post("/v0/mounts/{sid}")
async def provision(sid: str, body: dict):
    """Issue or reuse a short-lived workspace ticket for the session."""
    mode = body.get("mount_mode")
    if not re.fullmatch(r"[a-f0-9]{32}", sid) or mode not in {"ro", "rw"}:
        raise ValueError("invalid mount session")
    entry = mounts.get(sid)
    if entry is None:
        entry = mounts[sid] = Workspace(ROOT / sid, mode)
        entry.expiry = asyncio.get_running_loop().call_later(
            120, lambda: asyncio.create_task(cleanup(sid, entry)),
        )
    if entry.mode != mode or entry.closed:
        raise HTTPException(409, "mount session unavailable")
    return {"session_id": sid, "port": int(os.environ.get("MOUNT_SSH_PORT", SSH_PORT)),
            "token": entry.token, "host_key": HOST_KEY.export_public_key().decode("ascii").strip()}


@app.post("/v0/mounts/{sid}/attach")
async def attach(sid: str, body: dict):
    """Mount the client filesystem through the reverse listener and wait for SSHFS readiness."""
    entry = mounts.get(sid)
    if entry is None:
        raise HTTPException(404, "mount session unavailable")
    key = asyncssh.import_public_key(body["sftp_host_key"])
    public_key = key.export_public_key().decode("ascii").split()
    async with entry.lock:
        if entry.closed or not entry.listener or entry.connection.is_closed():
            raise HTTPException(409, "mount tunnel unavailable")
        if entry.ready:
            return {"state": "mounted"}
        port = entry.listener.get_port()
        entry.path.mkdir(mode=0o700, exist_ok=True)
        mount_options = [
            "cache=no", "dir_cache=no", "attr_timeout=0", "entry_timeout=0", "negative_timeout=0",
            "direct_io", "allow_other", "default_permissions", "uid=10001", "gid=10001",
            "nodev", "nosuid", "noexec", "password_stdin", "ServerAliveInterval=3",
            "ServerAliveCountMax=2", "ConnectTimeout=8", "StrictHostKeyChecking=yes",
            "NumberOfPasswordPrompts=1", "LogLevel=ERROR",
        ]
        if entry.mode == "ro":
            mount_options.append("ro")
        with tempfile.NamedTemporaryFile(mode="w", encoding="ascii") as known_hosts:
            known_hosts.write(f"[127.0.0.1]:{port} {' '.join(public_key[:2])}\n")
            known_hosts.flush()
            entry.process = await asyncio.create_subprocess_exec(
                "sshfs", "-f", "-p", str(port), "-o", ",".join(mount_options + [
                    "UserKnownHostsFile=" + known_hosts.name, "GlobalKnownHostsFile=/dev/null",
                ]), "workspace@127.0.0.1:/", str(entry.path), stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
            )
            asyncio.create_task(watch_process(sid, entry))
            entry.process.stdin.write((entry.token + "\n").encode("ascii"))
            await entry.process.stdin.drain()
            entry.process.stdin.close()
            for _ in range(120):
                if entry.process.returncode is not None or entry.connection.is_closed():
                    break
                if is_mounted(entry.path):
                    entry.ready = True
                    entry.expiry.cancel()
                    return {"state": "mounted"}
                await asyncio.sleep(0.1)
    await cleanup(sid, entry)
    raise HTTPException(502, "SSHFS mount did not become ready")


@app.get("/v0/mounts/{sid}")
async def status(sid: str):
    """Return the workspace's current mount readiness."""
    entry = mounts.get(sid)
    active = bool(entry and entry.ready and not entry.connection.is_closed()
                  and entry.process.returncode is None and is_mounted(entry.path))
    return {"state": "mounted" if active else "unavailable"}


@app.post("/v0/mounts/{sid}/release")
async def release(sid: str):
    """Release any mount resources still held for the session."""
    entry = mounts.get(sid)
    if entry:
        await cleanup(sid, entry, notify=False)
    return {"state": "released"}
