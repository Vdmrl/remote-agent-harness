"""Client-side SFTP jail and outbound SSH tunnel for a mounted workspace."""

import asyncio
import ntpath
import os
import stat
from contextlib import asynccontextmanager
from hmac import compare_digest
from pathlib import Path, PureWindowsPath

import asyncssh
from asyncssh.constants import FXF_APPEND, FXF_CREAT, FXF_EXCL, FXF_TRUNC, FXF_WRITE


def protected(name):
    """Identify workspace paths protected from remote access."""
    name = name.casefold()
    return name in {".git", ".rah", ".env"} or name.startswith(".env.")


def reserved(name):
    """Identify names reserved by Windows, including when the client runs on Linux."""
    if hasattr(ntpath, "isreserved"):
        return ntpath.isreserved(name)
    return PureWindowsPath(name).is_reserved()


class WorkspaceSFTP(asyncssh.SFTPServer):
    """Expose only the selected directory through a policy-enforcing SFTP server."""

    def __init__(self, channel, root, mode):
        self.root = Path(root).resolve(strict=True)
        if not self.root.is_dir() or mode not in {"ro", "rw"}:
            raise ValueError("mount requires a directory and a valid mode")
        super().__init__(channel, chroot=os.fsencode(self.root))
        self.mode = mode

    def local_path(self, path):
        """Map a remote path into the workspace and verify its local filesystem boundary."""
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
        """Provide AsyncSSH with the validated local path."""
        self.local_path(path)
        return super().map_path(path)

    def writable(self, *paths):
        """Check that the mount and its root permit the requested mutation."""
        if self.mode == "ro" or any(not path.strip(b"/.") for path in paths):
            raise asyncssh.SFTPPermissionDenied("workspace or root is read-only")

    def open(self, path, pflags, attrs):
        """Check permissions when opening a file for reading or writing."""
        if pflags & (FXF_WRITE | FXF_APPEND | FXF_CREAT | FXF_TRUNC | FXF_EXCL):
            self.writable(path)
        return super().open(path, pflags, attrs)

    def write(self, file_obj, offset, data):
        """Enforce writable mode for a previously opened handle."""
        self.writable()
        return super().write(file_obj, offset, data)

    def setstat(self, path, attrs):
        """Apply permitted attribute changes inside the workspace."""
        self.writable(path)
        return super().setstat(path, attrs)

    def lsetstat(self, path, attrs):
        """Use the workspace policy for link attribute changes."""
        return self.setstat(path, attrs)

    def fsetstat(self, file_obj, attrs):
        """Enforce writable mode before changing an open file's attributes."""
        self.writable()
        return super().fsetstat(file_obj, attrs)

    def mkdir(self, path, attrs):
        """Create a directory within the writable workspace."""
        self.writable(path)
        return super().mkdir(path, attrs)

    def remove(self, path):
        """Remove a file from the writable workspace."""
        self.writable(path)
        return super().remove(path)

    def rmdir(self, path):
        """Remove a directory from the writable workspace."""
        self.writable(path)
        return super().rmdir(path)

    def rename(self, oldpath, newpath):
        """Validate both paths before renaming a workspace entry."""
        self.writable(oldpath, newpath)
        return super().rename(oldpath, newpath)

    def posix_rename(self, oldpath, newpath):
        """Validate both paths before applying a POSIX rename."""
        self.writable(oldpath, newpath)
        return super().posix_rename(oldpath, newpath)

    def symlink(self, oldpath, newpath):
        """Reject remote attempts to create symbolic links."""
        raise asyncssh.SFTPPermissionDenied("links are disabled")

    link = symlink

    async def scandir(self, path):
        """Yield only directory entries the remote caller can access."""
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
    """Authenticate the local SFTP endpoint with its mount ticket token."""

    def __init__(self, token):
        self.token = token

    def password_auth_supported(self):
        """Enable password authentication for the mount ticket."""
        return True

    def validate_password(self, username, password):
        """Check the SFTP service account and its mount token."""
        return username == "workspace" and compare_digest(password.encode(), self.token.encode())


@asynccontextmanager
async def tunnel(host, ticket, root, mode):
    """Export a loopback-only SFTP service through the manager's reverse listener."""
    root = Path(root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("mount requires a local directory")
    local_key = asyncssh.generate_private_key("ssh-ed25519")
    manager_key = asyncssh.import_public_key(ticket["host_key"])
    async with (
        asyncssh.listen(
            "127.0.0.1", 0, server_factory=lambda: WorkspaceLogin(ticket["token"]),
            server_host_keys=[local_key], sftp_factory=lambda channel: WorkspaceSFTP(channel, root, mode),
            sftp_version=3, config=None, login_timeout=10,
        ) as sftp,
        asyncssh.connect(
            host, ticket["port"], username=ticket["session_id"], password=ticket["token"],
            known_hosts=([manager_key], [], []), client_keys=[], agent_path=None,
            config=None, connect_timeout=10, keepalive_interval=3, keepalive_count_max=2,
        ) as conn,
    ):
        listener = await conn.forward_remote_port("127.0.0.1", 0, "127.0.0.1", sftp.get_port())
        try:
            yield conn, local_key.export_public_key().decode("ascii").strip()
        finally:
            listener.close()
            await asyncio.wait_for(listener.wait_closed(), timeout=5)
