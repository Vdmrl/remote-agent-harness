"""BAF runner; hidden checkers and replays stay outside real model sessions."""
import argparse
import base64
import json
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import yaml

from rah.agent_variants import HARNESS_NAMES
from rah.baf_checks import check
from rah.client import Client, seed
from rah.common import DIAGNOSTIC_CODES


def tasks(root):
    """Load each benchmark specification together with its fixture directory."""
    result = []
    for path in Path(root).glob("tasks/*/task.yaml"):
        spec = yaml.safe_load(path.read_text(encoding="utf-8"))
        result.append((spec, path.parent))
    return sorted(result, key=lambda pair: pair[0]["id"])


def run_one(client, task, directory, repeat, replay=False, evidence=None, harness=None):
    """Provision, execute, and score one benchmark attempt, collecting its trace before release."""
    session_id = None
    result = {}
    outcome, passed, reason = "error", False, "run did not complete"
    started = time.monotonic()
    try:
        # Only the fixture directory crosses the trust boundary.
        options = {"harness": harness} if harness is not None else {}
        session_id = client.provision(seed(directory / "fixture"), **options)
        script = json.loads((directory / "replay.json").read_text(encoding="utf-8")) if replay else None
        operation = client.send(session_id, task["prompt"], request_id="baf-" + uuid.uuid4().hex, replay=script)
        result = client.wait(session_id, operation["request_id"], timeout=450)
        outcome = result["outcome"]
        files = client.collect(session_id)
        passed, reason = check(directory, files)
        if outcome != "completed":
            passed = False
            reason = "non-completed outcome: " + outcome + "; " + reason
        if evidence:
            target = Path(evidence) / f"{task['id']}-{repeat}-{session_id}"
            target.mkdir(parents=True, exist_ok=True)
            (target / "artifacts.json").write_text(json.dumps({k: base64.b64encode(v).decode() for k, v in files.items()}, indent=2), encoding="utf-8")
    except Exception as exc:
        reason = f"{type(exc).__name__}: {str(exc)[:240]}"
    finally:
        if session_id:
            if evidence:
                try:
                    target = Path(evidence) / f"{task['id']}-{repeat}-{session_id}"
                    target.mkdir(parents=True, exist_ok=True)
                    trace = client.request("GET", f"/v0/sessions/{session_id}/trace")
                    (target / "trace.json").write_text(json.dumps(trace, indent=2), encoding="utf-8")
                except Exception:
                    passed, reason = False, reason + "; trace unavailable"
            try:
                client.release(session_id)
            except Exception:
                passed, reason = False, reason + "; release failed"
    code = (result.get("error") or {}).get("code")
    return {"version": "0", "task": task["id"], "origin": task.get("origin", "course"), "repeat": repeat, "pass": passed, "reason": reason,
            "harness": result.get("harness", harness),
            "usage": result.get("usage", {}), "seconds": round(time.monotonic() - started, 3), "outcome": outcome,
            "provider": result.get("provider", "unknown"), "model": result.get("model", "unknown"),
            "synthetic": bool(replay or result.get("synthetic")), "session_id": session_id,
            "error_type": (result.get("error") or {}).get("type"), "error_code": code if isinstance(code, str) and code in DIAGNOSTIC_CODES else None}


def main():
    """Select benchmark cases and append results from concurrent attempts to JSONL."""
    parser = argparse.ArgumentParser(description="BAF runner (replay is synthetic infrastructure evidence)")
    parser.add_argument("--server", default=os.environ.get("RAH_SERVER", "http://localhost:8080"))
    parser.add_argument("--token", default=os.environ.get("RAH_CLIENT_TOKEN", ""))
    parser.add_argument("--root", type=Path, default=Path("baf"))
    parser.add_argument("--tasks", default="all", help="all, smoke (B1.1 through B9.1), or comma-separated IDs")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--harness", choices=HARNESS_NAMES)
    parser.add_argument("--replay", action="store_true")
    parser.add_argument("--output", type=Path, default=Path("results/baf.jsonl"))
    parser.add_argument("--evidence", type=Path, default=Path("results/evidence"))
    args = parser.parse_args()
    selected = tasks(args.root)
    if args.tasks == "smoke":
        smoke = {f"B{index}.1" for index in range(1, 10)}
        selected = [item for item in selected if item[0]["id"] in smoke]
        if {item[0]["id"] for item in selected} != smoke:
            parser.error("smoke requires every task from B1.1 through B9.1")
    elif args.tasks != "all":
        selected = [item for item in selected if item[0]["id"] in args.tasks.split(",")]
    if not selected or args.repeat < 1 or not 1 <= args.concurrency <= 32:
        parser.error("select tasks, positive repeat, and concurrency between 1 and 32")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    client = Client(args.server, args.token)
    failed = 0
    try:
        with args.output.open("a", encoding="utf-8") as log, ThreadPoolExecutor(args.concurrency) as pool:
            jobs = [pool.submit(run_one, client, spec, directory, repeat, args.replay, args.evidence, args.harness)
                    for repeat in range(1, args.repeat + 1) for spec, directory in selected]
            for job in as_completed(jobs):
                record = job.result()
                line = json.dumps(record, ensure_ascii=True)
                log.write(line + "\n")
                log.flush()
                print(line, flush=True)
                failed += not record["pass"]
    finally:
        client.close()
    raise SystemExit(bool(failed))


if __name__ == "__main__":
    main()
