import json

import pytest

from rah.baf_report import load_pair


def test_comparison_rejects_duplicate_and_replay_attempts(tmp_path):
    path = tmp_path / "pair.jsonl"
    meta = {"harness": "rah-baseline", "model": "demo-primary"}
    path.with_suffix(".metadata.json").write_text(json.dumps(meta))
    rows = [
        {"task": "B1.1", "repeat": n, "synthetic": False, **meta}
        for n in range(1, 4)
    ]

    def write():
        path.write_text("\n".join(map(json.dumps, rows)))

    write()
    assert load_pair(path, {"B1.1"}) == (meta, rows)

    rows[-1]["repeat"] = 2
    write()
    with pytest.raises(ValueError, match="exactly one record"):
        load_pair(path, {"B1.1"})

    rows[-1].update(repeat=3, synthetic=True)
    write()
    with pytest.raises(ValueError, match="synthetic"):
        load_pair(path, {"B1.1"})
