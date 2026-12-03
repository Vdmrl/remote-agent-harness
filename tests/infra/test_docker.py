"""Opt-in against an already running default-mock Compose stack."""
import base64
import json
import os
from pathlib import Path
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import docker
import httpx
import pytest

from rah.client import Client

pytestmark = pytest.mark.docker


def tool(name, args):
    return {"kind": "tool", "tool": name, "args": json.dumps(args), "text": ""}


def final():
    return {"kind": "final", "tool": "none", "args": "{}", "text": "done"}


@pytest.fixture
def client():
    token = os.environ["RAH_CLIENT_TOKEN"]
    value = Client(os.environ.get("RAH_SERVER", "http://localhost:8080"), token)
    yield value
    value.close()


def engine():
    return docker.DockerClient(base_url="npipe:////./pipe/dockerDesktopLinuxEngine" if os.name == "nt" else "unix:///var/run/docker.sock", timeout=10)


def compose_service(service):
    project = os.environ.get("COMPOSE_PROJECT_NAME", Path.cwd().name)
    container, = engine().containers.list(filters={"label": [
        f"com.docker.compose.project={project}", f"com.docker.compose.service={service}"]})
    return container


def test_real_tools_typed_errors_isolation_and_release(client):
    sid = client.provision({"binary": base64.b64encode(b"\x00\xff").decode()})
    try:
        script = [tool("exec", {"command": "id -u; cat /proc/self/status | grep CapEff; test ! -e /var/run/docker.sock; test -z \"$RAH_TOKEN$LLM_API_KEY\""}),
                  tool("read", {"path": "../etc/passwd"}), tool("exec", {"command": "ln -s /etc outside"}),
                  tool("read", {"path": "outside/passwd"}), tool("exec", {"command": "rm outside; echo failure >&2; exit 7"}),
                  tool("write", {"path": "answer.txt", "content": "42"}), final()]
        op = client.send(sid, "synthetic Docker isolation check", "isolation", script)
        assert client.wait(sid, op["request_id"])["outcome"] == "completed"
        repeated = client.send(sid, "synthetic Docker isolation check", "isolation", script)
        assert repeated["state"] == "finished"
        trace = client.request("GET", f"/v0/sessions/{sid}/trace")["events"]
        assert sum(event["type"] == "result" for event in trace) == 1
        tools = [event["data"] for event in trace if event["type"] == "tool"]
        assert [event["error_type"] for event in tools].count("tool") == 2
        assert any(event["exit_code"] == 7 and event["error_type"] == "command" for event in tools)
        files = client.collect(sid)
        assert files["binary"] == b"\x00\xff" and files["answer.txt"] == b"42"
        info = engine().containers.get("rah-" + sid).attrs
        host = info["HostConfig"]
        assert info["Config"]["User"] == "10001:10001"
        assert host["NetworkMode"] == "none" and host["ReadonlyRootfs"]
        assert host["CapDrop"] == ["ALL"] and host["PidsLimit"] == 64
        assert host["Memory"] == 256 * 1024 * 1024
        assert not host.get("Binds")
        assert not any(value.startswith(("RAH_TOKEN=", "LLM_API_KEY=")) for value in info["Config"]["Env"])
    finally:
        client.release(sid)
    with pytest.raises(docker.errors.NotFound):
        engine().containers.get("rah-" + sid)


def test_cancel_removes_child_processes_and_one_result(client):
    sid = client.provision()
    script = [tool("exec", {"command": "sleep 100 & wait"}), final()]
    op = client.send(sid, "synthetic cancellation check", "cancel", script)
    time.sleep(1)
    container = engine().containers.get("rah-" + sid)
    assert len(container.top()["Processes"]) >= 2
    client.cancel(sid)
    assert client.wait(sid, op["request_id"])["outcome"] == "cancelled"
    with pytest.raises(docker.errors.NotFound):
        engine().containers.get("rah-" + sid)
    trace = client.request("GET", f"/v0/sessions/{sid}/trace")["events"]
    assert sum(event["type"] == "result" for event in trace) == 1
    client.release(sid)


def test_timeout_removes_container(client):
    sid = client.provision()
    try:
        op = client.send(sid, "synthetic timeout check", "timeout", [tool("exec", {"command": "sleep 100 & wait"}), final()])
        result = client.wait(sid, op["request_id"], timeout=40)
        assert result["error"]["type"] == "timeout"
        with pytest.raises(docker.errors.NotFound):
            engine().containers.get("rah-" + sid)
    finally:
        client.release(sid)


@pytest.fixture
def worker_container(client):
    sid = client.provision()
    try:
        yield engine().containers.get("rah-" + sid)
    finally:
        client.release(sid)


def python_check(container, script):
    code, output = container.exec_run(["python", "-c", script])
    assert code == 0, output


def test_cpu_quota(worker_container):
    assert worker_container.attrs["HostConfig"]["NanoCpus"] == 1_000_000_000
    python_check(worker_container, """
from pathlib import Path
root = Path('/sys/fs/cgroup')
p = root / 'cpu.max'
if p.exists():
    quota, period = map(int, p.read_text().split())
else:
    quota, period = [int((root / 'cpu' / key).read_text()) for key in ('cpu.cfs_quota_us', 'cpu.cfs_period_us')]
assert quota == period > 0
""")


def test_memory_limit(worker_container):
    code, output = worker_container.exec_run(["python", "-c", "data = bytearray(270 * 1024**2)"])
    assert code == 137, output
    python_check(worker_container, "print('healthy')")


def test_pid_limit(worker_container):
    python_check(worker_container, """
import errno, subprocess
children = []
try:
    for _ in range(64):
        try:
            children.append(subprocess.Popen(['sleep', '10']))
        except OSError as exc:
            assert exc.errno == errno.EAGAIN
            assert 1 <= len(children) < 64
            break
    else:
        raise AssertionError('PID quota did not apply')
finally:
    for child in children:
        child.terminate()
    for child in children:
        child.wait()
""")


@pytest.mark.parametrize("path,limit", [("/tmp", 8), ("/work", 16)])
def test_tmpfs_limit(worker_container, path, limit):
    python_check(worker_container, f"""
import errno
with open('{path}/fill', 'wb', buffering=0) as stream:
    try:
        for _ in range({limit + 1}):
            stream.write(bytes(1024**2))
    except OSError as exc:
        assert exc.errno == errno.ENOSPC
    else:
        raise AssertionError('tmpfs quota did not apply')
""")


def test_rootfs_and_secret_isolation(worker_container):
    canary = os.environ.get("LLM_API_KEY", "ci-sandbox-canary").encode()
    proxy = compose_service("llm-proxy")
    assert b"LLM_API_KEY=" + canary in [item.encode() for item in proxy.attrs["Config"]["Env"]]
    assert canary not in worker_container.exec_run(["env"]).output
    python_check(worker_container, """
import errno, os
from pathlib import Path
assert os.getuid() == os.getgid() == 10001
assert int(next(line.split()[1] for line in Path('/proc/self/status').read_text().splitlines()
                if line.startswith('CapEff:')), 16) == 0
assert not {'RAH_TOKEN', 'CLIENT_TOKENS', 'LLM_API_KEY'} & os.environ.keys()
assert not Path('/app/.env').exists()
assert not Path('/var/run/docker.sock').exists()
try:
    Path('/rootfs-write').touch()
except OSError as exc:
    assert exc.errno in (errno.EROFS, errno.EACCES)
else:
    raise AssertionError('root filesystem writable')
""")


def test_network_profiles(client):
    for profile in ("none", "allowlist"):
        sid = client.provision(network_profile=profile)
        try:
            container = engine().containers.get("rah-" + sid)
            python_check(container, f"""
import os, urllib.request, urllib.error
assert ('HTTP_PROXY' in os.environ) == ({profile!r} == 'allowlist')
for name in ('llm-proxy', 'harness', 'denied.rah.test', '127.0.0.1', '169.254.10.1'):
    try:
        urllib.request.urlopen('http://' + name + ':8000/health', timeout=3)
    except urllib.error.URLError as exc:
        if {profile!r} == 'allowlist':
            assert exc.code == 403
    else:
        raise AssertionError('unexpected network access')
if {profile!r} == 'allowlist':
    assert urllib.request.urlopen('http://fixture.rah.test:8000/', timeout=5).status == 200
else:
    try:
        urllib.request.urlopen('http://fixture.rah.test:8000/', timeout=3)
    except urllib.error.URLError:
        pass
    else:
        raise AssertionError('none reached the fixture')
""")
        finally:
            client.release(sid)


def test_parallel_workspaces(client):
    def check(index):
        sid = client.provision()
        try:
            replay = [tool("exec", {"command": f"printf {index} > isolated; sleep 2; test $(cat isolated) = {index}"}), final()]
            run = client.send(sid, "parallel check", replay=replay)
            assert client.wait(sid, run["request_id"])["outcome"] == "completed"
            assert client.collect(sid)["isolated"] == str(index).encode()
        finally:
            client.release(sid)
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(check, range(3)))


def test_harness_restart_reaps_orphan(client):
    docker_client = engine()
    harness = compose_service("harness")
    sid = client.provision()
    replay = [tool("exec", {"command": "sleep 100 & wait"}), final()]
    op = client.send(sid, "restart check", request_id="restart-check", replay=replay)
    worker = docker_client.containers.get("rah-" + sid)
    deadline = time.monotonic() + 10
    while len(worker.top()["Processes"]) < 3:
        assert time.monotonic() < deadline
        time.sleep(0.1)
    harness.kill()
    harness.start()
    deadline = time.monotonic() + 30
    while True:
        try:
            fresh = client.provision()
            break
        except (httpx.HTTPError, RuntimeError):
            assert time.monotonic() < deadline
            time.sleep(0.2)
    try:
        with pytest.raises(docker.errors.NotFound):
            docker_client.containers.get("rah-" + sid)
        recovered = client.send(sid, "restart check", request_id=op["request_id"], replay=replay)
        assert recovered["state"] == "finished"
        assert recovered["result"]["outcome"] == "failed"
        events = client.request("GET", f"/v0/sessions/{sid}/trace")["events"]
        assert [event["type"] for event in events] == ["started", "model", "result"]
        assert [event["id"] for event in events] == [1, 2, 3]
        with pytest.raises(httpx.HTTPStatusError) as collision:
            client.send(sid, "different request", request_id=op["request_id"])
        assert collision.value.response.status_code == 409
    finally:
        client.release(fresh)
