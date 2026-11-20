"""Measure seed sandbox provisioning, Docker exec and idle memory."""
import argparse
import json
import math
import os
from pathlib import Path
import statistics
import time

import docker

from rah.client import Client


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=10)
    parser.add_argument("--output", type=Path, default=Path("results/sandbox-bench.json"))
    args = parser.parse_args()
    if args.repeats < 10:
        parser.error("at least 10 repeats required")
    client = Client(os.getenv("RAH_SERVER", "http://localhost:8080"), os.environ["RAH_CLIENT_TOKEN"])
    engine = (docker.DockerClient(base_url="npipe:////./pipe/dockerDesktopLinuxEngine")
              if os.name == "nt" and not os.getenv("DOCKER_HOST") else docker.from_env())
    samples = {"cold_start_ms": [], "exec_ms": [], "memory_mib": []}
    try:
        for _ in range(args.repeats):
            start = time.perf_counter()
            sid = client.provision()
            try:
                container = engine.containers.get("rah-" + sid)
                assert container.status == "running"
                samples["cold_start_ms"].append((time.perf_counter() - start) * 1000)
                start = time.perf_counter()
                if container.exec_run(["/bin/true"]).exit_code:
                    raise RuntimeError("sandbox exec failed")
                samples["exec_ms"].append((time.perf_counter() - start) * 1000)
                memory = container.stats(stream=False, one_shot=True)["memory_stats"]
                counters = memory["stats"]
                cache = counters.get("total_inactive_file", counters.get("inactive_file", 0))
                samples["memory_mib"].append((memory["usage"] - cache) / 1048576)
            finally:
                client.release(sid)
        result = {"repeats": args.repeats, "engine": engine.version()["Version"], "p95": "nearest rank",
                  "metrics": {name: {"samples": values, "median": statistics.median(values),
                                     "p95": sorted(values)[math.ceil(.95 * len(values)) - 1]}
                              for name, values in samples.items()}}
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(result["metrics"], indent=2))
    finally:
        engine.close()
        client.close()
