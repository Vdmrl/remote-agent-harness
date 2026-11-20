"""Summarize a single complete BAF run for the checkpoint report."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import statistics

from rah.baf import tasks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    args = parser.parse_args()
    records = [json.loads(line) for line in args.input.read_text(encoding="utf-8").splitlines()]
    ids = {task["id"] for task, _ in tasks("baf")}
    if len(records) != len(ids) or {item["task"] for item in records} != ids:
        parser.error("input must contain one record per task")
    groups = defaultdict(list)
    for item in records:
        groups[item["task"].split(".")[0], item.get("origin", "course")].append(item)
    print("| Group | Origin | Pass | Mean s | Input tokens | Output tokens | Total tokens |")
    print("|---|---|---:|---:|---:|---:|---:|")
    fields = ("prompt_tokens", "completion_tokens", "total_tokens")
    for (group, origin), items in [*sorted(groups.items()), (("Total", "all"), records)]:
        count = sum(item["pass"] for item in items)
        mean = statistics.mean(item["seconds"] for item in items)
        tokens = [sum(item["usage"].get(field, 0) for item in items) for field in fields]
        print(f"| {group} | {origin} | {count}/{len(items)} ({count / len(items):.1%}) | {mean:.2f} | "
              + " | ".join(map(str, tokens)) + " |")


if __name__ == "__main__":
    main()
