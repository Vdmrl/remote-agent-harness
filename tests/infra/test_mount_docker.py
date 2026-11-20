"""Live Reverse SFTP tests against the mock-provider Compose stack."""

import asyncio
import json
import os
import time

import docker
import pytest

from test_docker import engine
from rah.client import Client

pytestmark = pytest.mark.docker


@pytest.fixture
def client():
    value = Client(os.environ.get("RAH_SERVER", "http://localhost:8080"), os.environ["RAH_CLIENT_TOKEN"])
    try:
        yield value
    finally:
        value.close()


def run_command(client, sid, command):
    replay = [
        {"kind": "tool", "tool": "exec", "args": json.dumps({"command": command}), "text": ""},
        {"kind": "final", "tool": "none", "args": "{}", "text": "done"},
    ]
    return client.send(sid, "Run the mounted workspace check", replay=replay)["request_id"]


def assert_exit(client, sid, command, exit_code=0):
    rid = run_command(client, sid, command)
    result = client.wait(sid, rid, timeout=40)
    assert result["outcome"] == "completed", result
    events = client.request("GET", f"/v0/sessions/{sid}/trace")["events"]
    assert [event["data"]["exit_code"] for event in events if event["type"] == "tool"][-1] == exit_code


def assert_mount_gone(sid):
    docker_client = engine()
    managers = docker_client.containers.list(filters={"label": "com.docker.compose.service=mount-manager"})
    assert len(managers) == 1
    code, output = managers[0].exec_run(["sh", "-c", f"test ! -e /mounts/{sid}"])
    assert code == 0, output
    with pytest.raises(docker.errors.NotFound):
        docker_client.containers.get("rah-" + sid)


def test_mounted_workspace_is_bidirectional_and_released(client, tmp_path):
    (tmp_path / "note.txt").write_text("before", encoding="utf-8")

    async def exercise():
        async with client.mount(tmp_path, "rw") as (sid, _):
            await asyncio.to_thread(assert_exit, client, sid, 'test "$(cat note.txt)" = before')
            (tmp_path / "note.txt").write_text("after", encoding="utf-8")
            await asyncio.to_thread(assert_exit, client, sid,
                                    'test "$(cat note.txt)" = after && printf agent > agent.txt')
            assert (tmp_path / "agent.txt").read_bytes() == b"agent"
            config = await asyncio.to_thread(lambda: engine().containers.get("rah-" + sid).attrs)
            host = config["HostConfig"]
            assert config["Config"]["User"] == "10001:10001"
            assert host["ReadonlyRootfs"] and host["CapDrop"] == ["ALL"]
            assert not host["CapAdd"] and not host["Devices"]
            assert "no-new-privileges:true" in host["SecurityOpt"]
            work, = [mount for mount in config["Mounts"] if mount["Destination"] == "/work"]
            assert work["Type"] == "bind" and work["Propagation"] == "rslave" and work["RW"]
            released = await asyncio.to_thread(client.release, sid)
            assert released["state"] == "released" and not released["artifacts_lost"]
        await asyncio.to_thread(assert_mount_gone, sid)
        assert (tmp_path / "agent.txt").read_bytes() == b"agent"

    asyncio.run(exercise())


def test_mounted_shared_edit_last_completed_write_visible(client, tmp_path):
    target = tmp_path / "shared"
    target.write_bytes(b"initial")

    async def exercise():
        async with client.mount(tmp_path, "rw") as (sid, _):
            rid = await asyncio.to_thread(run_command, client, sid,
                'printf agent-before > shared; touch agent-ready; while [ ! -f client-done ]; do sleep .1; done; '
                'test "$(cat shared)" = client && printf agent-after > shared')
            async with asyncio.timeout(12):
                while not (tmp_path / "agent-ready").exists():
                    await asyncio.sleep(0.05)
            target.write_bytes(b"client")
            (tmp_path / "client-done").touch()
            result = await asyncio.to_thread(client.wait, sid, rid, 20)
            assert result["outcome"] == "completed"
            trace = await asyncio.to_thread(client.request, "GET", f"/v0/sessions/{sid}/trace")
            assert next(event["data"]["exit_code"] for event in trace["events"] if event["type"] == "tool") == 0
            assert target.read_bytes() == b"agent-after"
            await asyncio.to_thread(assert_exit, client, sid, "test -r shared")
        await asyncio.to_thread(assert_mount_gone, sid)

    asyncio.run(exercise())


def test_mounted_workspace_readonly_and_git_guard(client, tmp_path):
    (tmp_path / "visible").write_bytes(b"visible")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_bytes(b"protected")

    async def exercise():
        async with client.mount(tmp_path, "ro") as (sid, _):
            await asyncio.to_thread(assert_exit, client, sid,
                                    'test "$(cat visible)" = visible && ! touch new')
            config = await asyncio.to_thread(lambda: engine().containers.get("rah-" + sid).attrs)
            work, = [mount for mount in config["Mounts"] if mount["Destination"] == "/work"]
            assert not work["RW"]
        async with client.mount(tmp_path, "rw") as (sid, _):
            await asyncio.to_thread(assert_exit, client, sid,
                                    '! cat .git/config && ! (printf blocked > .git/config)')
        assert not (tmp_path / "new").exists()
        assert (tmp_path / ".git" / "config").read_bytes() == b"protected"

    asyncio.run(exercise())


def test_mounted_workspace_disconnect_breaks_running_io_and_cleans_up(client, tmp_path):
    (tmp_path / "note").write_bytes(b"keep")

    async def exercise():
        async with client.mount(tmp_path, "rw") as (sid, conn):
            rid = await asyncio.to_thread(run_command, client, sid,
                                          'touch ready; for i in $(seq 1 20); do cat note || exit 3; sleep 1; done')
            async with asyncio.timeout(12):
                while not (tmp_path / "ready").exists():
                    await asyncio.sleep(0.05)
            start = time.monotonic()
            conn.abort()
            result = await asyncio.to_thread(client.wait, sid, rid, 20)
            assert result["outcome"] == "failed" and result["error"]["type"] == "sandbox"
            assert time.monotonic() - start < 20
            await asyncio.to_thread(assert_mount_gone, sid)
        assert (tmp_path / "note").read_bytes() == b"keep"

    asyncio.run(exercise())
