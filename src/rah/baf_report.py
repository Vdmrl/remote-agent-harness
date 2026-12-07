"""Summarize complete BAF runs for checkpoint reports."""
import argparse
import json
import math
import statistics
from collections import defaultdict
from pathlib import Path

import yaml

from rah.baf import tasks


def load_pair(path, ids):
    """Read one live result set and validate its task coverage and pair metadata."""
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    wanted = {(tid, repeat) for tid in ids for repeat in range(1, 4)}
    if len(rows) != len(wanted) or {(r["task"], r["repeat"]) for r in rows} != wanted:
        raise ValueError(f"{path}: expected exactly one record per task and repeat (1–3)")
    if any(r["synthetic"] for r in rows):
        raise ValueError(f"{path}: synthetic results cannot be used in the live comparison")
    meta = json.loads(path.with_suffix(".metadata.json").read_text(encoding="utf-8"))
    if any(r["harness"] != meta["harness"] or r["model"] not in (meta["model"], "unknown", None) for r in rows):
        raise ValueError(f"{path}: results do not match the recorded harness and model")
    return meta, rows


def rate(rows):
    """Return the fraction of attempts that passed."""
    return statistics.mean(row["pass"] for row in rows)


def comparison(paths):
    """Print the checkpoint matrix and the basis comparison for composite tasks."""
    specs = {spec["id"]: spec for spec, _ in tasks("baf")}
    pairs = [load_pair(path, specs) for path in paths]
    labels = [meta["pair"] for meta, _ in pairs]
    keys = sorted({(tid.split(".")[0], spec.get("origin", "course")) for tid, spec in specs.items()})

    def row_groups(rows):
        grouped = defaultdict(list)
        for row in rows:
            tid = row["task"]
            grouped[tid.split(".")[0], specs[tid].get("origin", "course")].append(row)
        return grouped

    grouped = [row_groups(rows) for _, rows in pairs]
    def cell(rows):
        rates = [rate([r for r in rows if r["repeat"] == n]) for n in range(1, 4)]
        median = statistics.median(r["seconds"] for r in rows)
        tokens = statistics.mean(r["usage"].get("total_tokens", 0) for r in rows)
        return f'{sum(r["pass"] for r in rows)}/{len(rows)} ({rate(rows):.1%}) · {min(rates):.0%}–{max(rates):.0%} · {median:.1f} s · {tokens:.0f} tok'

    print("Quality · repeat min–max · median time · mean recorded tokens per attempt (missing usage = 0).\n")
    print("| BAF · origin | " + " | ".join(labels) + " |")
    print("|---|" + "---|" * len(labels))
    for key in keys:
        print(f"| {' · '.join(key)} | " + " | ".join(cell(groups[key]) for groups in grouped) + " |")
    print("| Total | " + " | ".join(cell(rows) for _, rows in pairs) + " |")
    catalog = yaml.safe_load(Path("baf/catalog.yaml").read_text(encoding="utf-8"))
    print("\nProduct of pooled atomic pass rates assumes independent steps. Agreement means within one of three attempts.\n")
    print("| Composite | Decomposition | " + " | ".join(labels) + " |")
    print("|---|---|" + "---|" * len(labels))
    for task in catalog["composite"] + catalog["custom_composite"]:
        tid, parts = task["id"], task["decomposition"]
        cells = []
        for _, rows in pairs:
            atoms = [rate([r for r in rows if r["task"].startswith(part + ".")]) for part in parts]
            expected = math.prod(atoms)
            actual = rate([r for r in rows if r["task"] == tid])
            verdict = "within" if abs(actual - expected) <= 1 / 3 + 1e-9 else "outside"
            cells.append(f'{", ".join(f"{p:.0%}" for p in atoms)} → {expected:.0%} vs {actual:.0%} ({verdict})')
        print(f"| {tid} | {' → '.join(parts)} | " + " | ".join(cells) + " |")


def main():
    """Generate a single-run summary or the live checkpoint comparison."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", nargs="+", type=Path)
    parser.add_argument("--cp3", action="store_true")
    args = parser.parse_args()
    if args.cp3:
        try:
            comparison(args.input)
        except ValueError as exc:
            parser.error(str(exc))
        return
    if len(args.input) != 1:
        parser.error("specify one input, or use --cp3 for a multi-pair comparison")
    records = [json.loads(line) for line in args.input[0].read_text(encoding="utf-8").splitlines()]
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
