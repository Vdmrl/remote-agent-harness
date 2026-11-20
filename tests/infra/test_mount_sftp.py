import asyncio
from contextlib import asynccontextmanager
import os
import subprocess

import asyncssh
import pytest

from rah.mount_client import WorkspaceLogin, WorkspaceSFTP


@asynccontextmanager
async def sftp_session(root, mode):
    key = asyncssh.generate_private_key("ssh-ed25519")
    async with asyncssh.listen(
        "127.0.0.1", 0, server_factory=lambda: WorkspaceLogin("local-test"),
        server_host_keys=[key], sftp_factory=lambda channel: WorkspaceSFTP(channel, root, mode),
        config=None,
    ) as server:
        async with asyncssh.connect(
            "127.0.0.1", server.get_port(), username="workspace", password="local-test",
            known_hosts=([asyncssh.import_public_key(key.export_public_key())], [], []),
            client_keys=[], agent_path=None, config=None,
        ) as connection:
            async with connection.start_sftp_client() as sftp:
                yield sftp


def test_sftp_rw_blocks_traversal_links_and_service_files(tmp_path):
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret").write_bytes(b"outside")
    (root / ".git").mkdir(parents=True)
    (root / ".git" / "config").write_bytes(b"git")
    (root / ".rah").mkdir()
    (root / ".rah" / "data").write_bytes(b"internal")
    try:
        (root / "outside-link").symlink_to(outside, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(root / "outside-link"), str(outside)],
                       check=True, capture_output=True)

    async def exercise():
        async with sftp_session(root, "rw") as sftp:
            for path in ("../outside/secret", "/outside-link/secret", ".git/config", ".rah/data", ".env"):
                with pytest.raises(asyncssh.SFTPPermissionDenied):
                    await sftp.open(path, "rb")
                with pytest.raises(asyncssh.SFTPPermissionDenied):
                    await sftp.open(path, "wb")
            names = await sftp.listdir("/")
            assert not {".git", ".rah", "outside-link"} & set(names)
            async with sftp.open("/normal", "wb") as output:
                await output.write(b"ok")
            await sftp.rename("/normal", "/renamed")
            assert (root / "renamed").read_bytes() == b"ok"
            assert (root / ".git" / "config").read_bytes() == b"git"
            assert (outside / "secret").read_bytes() == b"outside"

    asyncio.run(exercise())


def test_sftp_readonly_denies_mutations(tmp_path):
    (tmp_path / "readable").write_bytes(b"contents")

    async def exercise():
        async with sftp_session(tmp_path, "ro") as sftp:
            async with sftp.open("/readable", "rb") as source:
                assert await source.read() == b"contents"
                with pytest.raises(asyncssh.SFTPPermissionDenied):
                    await source.setstat(asyncssh.SFTPAttrs(size=0))
            for operation in (
                sftp.open("/readable", "wb"), sftp.remove("/readable"),
                sftp.rename("/readable", "/new"), sftp.mkdir("/new"),
                sftp.rmdir("/new"), sftp.setstat("/readable", asyncssh.SFTPAttrs(size=0)),
            ):
                with pytest.raises(asyncssh.SFTPPermissionDenied):
                    await operation
        assert (tmp_path / "readable").read_bytes() == b"contents"

    asyncio.run(exercise())
