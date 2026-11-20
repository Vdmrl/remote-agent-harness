from concurrent.futures import ThreadPoolExecutor
import json
import os
import subprocess
import sys

import pytest

from conftest import HELD_PROMPT, TOKEN


@pytest.mark.parametrize("mode", ["ro", "rw"])
def test_headless_cli_mount_send_resume_cancel_and_release(gateway, tmp_path, mode):
    mock, server = gateway
    env = {**os.environ, "RAH_SERVER": server, "RAH_CLIENT_TOKEN": TOKEN}
    cli = [sys.executable, "-m", "rah.client"]

    def run(*args):
        return subprocess.run([*cli, *args], env=env, text=True, capture_output=True, timeout=45, check=True).stdout

    assert json.loads(run("connect"))["status"] == "connected"
    with ThreadPoolExecutor(max_workers=1) as executor:
        process = subprocess.Popen(
            [*cli, "provision", "--mount", str(tmp_path), "--mount-mode", mode],
            env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        try:
            line = executor.submit(process.stdout.readline).result(timeout=45)
            sid = json.loads(line)["session_id"]
            assert mock.sessions[sid]["mode"] == mode and mock.sessions[sid]["attached"]
            request_id = json.loads(run("send", sid, HELD_PROMPT))["request_id"]
            assert json.loads(run("cancel", sid))["state"] == "released"
            events = [json.loads(line) for line in run("events", sid, "--after", "1").splitlines()]
            assert [item["type"] for item in events] == ["model", "tool", "result"]
            assert events[-1]["data"] == {"request_id": request_id, "outcome": "cancelled"}
            assert json.loads(run("release", sid))["state"] == "released"
            assert process.wait(timeout=10) == 0
            assert sid in mock.released and sid in mock.closed_tunnels
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)
            process.stdout.close()
            process.stderr.close()
