"""Client-side SFTP jail and outbound SSH tunnel for a mounted workspace."""

import asyncio
from contextlib import asynccontextmanager
from hmac import compare_digest
import ntpath
import os
from pathlib import Path, PureWindowsPath
import stat

import asyncssh
from asyncssh.constants import FXF_APPEND, FXF_CREAT, FXF_EXCL, FXF_TRUNC, FXF_WRITE


def protected(name):
    name = name.casefold()
    return name in {".git", ".rah", ".env"} or name.startswith(".env.")


def reserved(name):
    if hasattr(ntpath, "isreserved"):
        return ntpath.isreserved(name)
    return PureWindowsPath(name).is_reserved()


class WorkspaceSFTP(asyncssh.SFTPServer):
    def __init__(self, channel, root, mode):
        self.root = Path(root).resolve(strict=True)
        if not self.root.is_dir() or mode not in {"ro", "rw"}:
            raise ValueError("mount requires a directory and a valid mode")
        super().__init__(channel, chroot=os.fsencode(self.root))
        self.mode = mode

    def local_path(self, path):
        parts = os.fsdecode(path).split("/")
        target = self.root
        for part in parts:
            if part in {"", "."}:
                continue
            if (part == ".." or protected(part) or part.endswith((".", " "))
                    or any(c in part for c in "\\:\x00") or reserved(part)):
                raise asyncssh.SFTPPermissionDenied("path is outside the workspace policy")
            target /= part
            try:
                info = target.lstat()
            except FileNotFoundError:
                continue
            if (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))
                    or (stat.S_ISREG(info.st_mode) and info.st_nlink > 1)):
                raise asyncssh.SFTPPermissionDenied("links and special files are disabled")
        resolved = target.resolve()
        if not resolved.is_relative_to(self.root) or any(protected(p) for p in resolved.relative_to(self.root).parts):
            raise asyncssh.SFTPPermissionDenied("path is outside the workspace policy")
        return target

    def map_path(self, path):
        self.local_path(path)
        return super().map_path(path)

    def writable(self, *paths):
        if self.mode == "ro" or any(not path.strip(b"/.") for path in paths):
            raise asyncssh.SFTPPermissionDenied("workspace or root is read-only")

    def open(self, path, pflags, attrs):
        if pflags & (FXF_WRITE | FXF_APPEND | FXF_CREAT | FXF_TRUNC | FXF_EXCL):
            self.writable(path)
        return super().open(path, pflags, attrs)

    def write(self, file_obj, offset, data):
        self.writable()
        return super().write(file_obj, offset, data)

    def setstat(self, path, attrs):
        self.writable(path)
        return super().setstat(path, attrs)

    def lsetstat(self, path, attrs):
        return self.setstat(path, attrs)

    def fsetstat(self, file_obj, attrs):
        self.writable()
        return super().fsetstat(file_obj, attrs)

    def mkdir(self, path, attrs):
        self.writable(path)
        return super().mkdir(path, attrs)

    def remove(self, path):
        self.writable(path)
        return super().remove(path)

    def rmdir(self, path):
        self.writable(path)
        return super().rmdir(path)

    def rename(self, oldpath, newpath):
        self.writable(oldpath, newpath)
        return super().rename(oldpath, newpath)

    def posix_rename(self, oldpath, newpath):
        self.writable(oldpath, newpath)
        return super().posix_rename(oldpath, newpath)

    def symlink(self, oldpath, newpath):
        raise asyncssh.SFTPPermissionDenied("links are disabled")

    link = symlink

    async def scandir(self, path):
        with os.scandir(self.local_path(path)) as entries:
            for entry in entries:
                name = os.fsencode(entry.name)
                try:
                    self.local_path(path.rstrip(b"/") + b"/" + name)
                    info = entry.stat(follow_symlinks=False)
                except (asyncssh.SFTPPermissionDenied, FileNotFoundError):
                    continue
                yield asyncssh.SFTPName(name, attrs=asyncssh.SFTPAttrs.from_local(info))


class WorkspaceLogin(asyncssh.SSHServer):
    def __init__(self, token):
        self.token = token

    def password_auth_supported(self):
        return True

    def validate_password(self, username, password):
        return username == "workspace" and compare_digest(password.encode(), self.token.encode())


@asynccontextmanager
async def tunnel(host, ticket, root, mode):
    """Export a loopback-only SFTP service through the manager's reverse listener."""
    root = Path(root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("mount requires a local directory")
    local_key = asyncssh.generate_private_key("ssh-ed25519")
    manager_key = asyncssh.import_public_key(ticket["host_key"])
    async with asyncssh.listen(
        "127.0.0.1", 0, server_factory=lambda: WorkspaceLogin(ticket["token"]),
        server_host_keys=[local_key], sftp_factory=lambda channel: WorkspaceSFTP(channel, root, mode),
        sftp_version=3, config=None, login_timeout=10,
    ) as sftp:
        async with asyncssh.connect(
            host, ticket["port"], username=ticket["session_id"], password=ticket["token"],
            known_hosts=([manager_key], [], []), client_keys=[], agent_path=None,
            config=None, connect_timeout=10, keepalive_interval=3, keepalive_count_max=2,
        ) as conn:
            listener = await conn.forward_remote_port("127.0.0.1", 0, "127.0.0.1", sftp.get_port())
            try:
                yield conn, local_key.export_public_key().decode("ascii").strip()
            finally:
                listener.close()
                await asyncio.wait_for(listener.wait_closed(), timeout=5)
