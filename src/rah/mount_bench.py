"""Measure filesystem operations inside a worker with a live SSHFS workspace."""

import argparse
import asyncio
import json
import math
import os
from pathlib import Path
import platform
import shlex
import statistics
import tempfile

from rah.client import Client


MEASURE = """\
import json
import os
from pathlib import Path
import sys
import time

index = sys.argv[1]
entries = Path('tree')
sample = {}

def measure(name, operation):
    started = time.perf_counter_ns()
    result = operation()
    sample[name] = (time.perf_counter_ns() - started) / 1_000_000
    return result

assert measure('stat_walk', lambda: [p.stat() for p in entries.rglob('*')])
assert measure('small_read', lambda: sum(len(p.read_bytes()) for p in entries.glob('*/*.bin'))) == 16 * 4096
assert measure('large_read', lambda: len(Path('large.bin').read_bytes())) == 4 * 1024 * 1024
payload = bytes(65536)
assert measure('write', lambda: Path('output-' + index).write_bytes(payload)) == len(payload)
Path('sample-' + index + '.json').write_text(json.dumps({'ms': sample, 'worker': os.uname().release}))
"""


def make_fixture(root):
    for group in range(4):
        directory = root / "tree" / f"group-{group}"
        directory.mkdir(parents=True)
        for index in range(4):
            (directory / f"{index}.bin").write_bytes(bytes(4096))
    (root / "large.bin").write_bytes(bytes(4 * 1024 * 1024))


async def benchmark(client, root, repeats, ssh_host):
    async with client.mount(root, "rw", ssh_host) as (sid, _):
        for start in range(0, repeats, 10):
            replay = [
                {"kind": "tool", "tool": "exec",
                 "args": json.dumps({"command": f"python -c {shlex.quote(MEASURE)} {index}"}), "text": ""}
                for index in range(start, min(start + 10, repeats))
            ]
            replay.append({"kind": "final", "tool": "none", "args": "{}", "text": "done"})
            op = await asyncio.to_thread(client.send, sid, "Measure the live filesystem", replay=replay)
            result = await asyncio.to_thread(client.wait, sid, op["request_id"])
            if result["outcome"] != "completed":
                raise RuntimeError(f"filesystem benchmark failed: {result.get('error')}")
        samples = [json.loads((root / f"sample-{i}.json").read_text()) for i in range(repeats)]
    metrics = {}
    for operation in samples[0]["ms"]:
        values = [sample["ms"][operation] for sample in samples]
        metrics[operation] = {"samples_ms": values, "median_ms": statistics.median(values),
                              "p95_ms": sorted(values)[math.ceil(0.95 * repeats) - 1]}
    return {"workspace": "reverse-sftp-sshfs", "repeats": repeats, "client": platform.platform(),
            "worker_kernel": samples[0]["worker"], "small_files": 16, "small_file_bytes": 4096,
            "large_file_bytes": 4 * 1024 * 1024, "write_bytes": 65536,
            "p95_method": "nearest rank", "operations": metrics}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", default=os.environ.get("RAH_SERVER", "http://localhost:8080"))
    parser.add_argument("--token", default=os.environ.get("RAH_CLIENT_TOKEN", ""))
    parser.add_argument("--ssh-host", default=os.environ.get("RAH_MOUNT_SSH_HOST"))
    parser.add_argument("--repeats", type=int, default=10)
    parser.add_argument("--output", type=Path, default=Path("results/mount-bench.json"))
    args = parser.parse_args()
    if args.repeats < 10:
        parser.error("--repeats must be at least 10")
    client = Client(args.server, args.token)
    try:
        with tempfile.TemporaryDirectory(prefix="rah-mount-bench-") as temporary:
            root = Path(temporary)
            make_fixture(root)
            result = asyncio.run(benchmark(client, root, args.repeats, args.ssh_host))
    finally:
        client.close()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    for operation, stats in result["operations"].items():
        print(f"{operation:12} median {stats['median_ms']:8.3f} ms  p95 {stats['p95_ms']:8.3f} ms")
