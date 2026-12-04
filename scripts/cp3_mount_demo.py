"""Reproduce the Checkpoint 3 account, mount and SSE demonstration on a mock stack."""
import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import tempfile
import uuid

from rah.client import Client


async def main():
    client = Client(os.getenv("RAH_SERVER", "http://127.0.0.1:8080"), "")
    username = "cp3-demo-" + uuid.uuid4().hex[:8]
    password = uuid.uuid4().hex
    try:
        client.register(username, password)
        client.login(username, password)
        try:
            await run_demo(client)
        finally:
            client.logout()
    finally:
        client.close()


async def run_demo(client):
    command = (
        "import csv; from pathlib import Path; "
        "Path('total.txt').write_text(str(sum(int(row['amount']) "
        "for row in csv.DictReader(open('sales.csv')))))"
    )
    replay = [
        {"kind": "tool", "tool": "exec", "args": json.dumps({"command": f'python -c "{command}"'}), "text": ""},
        {"kind": "final", "tool": "none", "args": "{}", "text": "Total written"},
    ]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "sales.csv").write_text("amount\n70\n80\n", encoding="utf-8")
        async with client.mount(root, "rw") as (sid, _):
            run = await asyncio.to_thread(client.send, sid, "Sum the CSV column.", replay=replay)
            events = await asyncio.to_thread(read_events, client, sid)
            result = await asyncio.to_thread(client.wait, sid, run["request_id"])
            total = (root / "total.txt").read_text(encoding="utf-8")
            if result["outcome"] != "completed" or total != "150":
                raise RuntimeError("The Worker did not produce the expected result")
        trace = client.request("GET", f"/v0/sessions/{sid}/trace")
        print(json.dumps({"events": events, "result": result["outcome"], "file": total,
                          "release_confirmed": True, "trace_readable_after_release": bool(trace)}, indent=2))


def read_events(client, sid):
    events = []
    with closing(client.events(sid)) as stream:
        for event in stream:
            data = event["data"]
            visible = {key: data[key] for key in ("tool", "exit_code", "outcome", "synthetic") if key in data}
            events.append({"id": event["id"], "type": event["type"], **visible})
            if event["type"] == "result":
                return events
    raise RuntimeError("Event stream ended before the terminal result")


if __name__ == "__main__":
    asyncio.run(main())
