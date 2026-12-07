"""Trusted host-side artifact checks. Never execute collected code on the host."""
import ast
import base64
import json
import os
import subprocess
import uuid
from pathlib import Path

import yaml
from jsonschema import validate

CHECK_PROGRAM = """
import base64, json, pathlib, signal, sys
payload = json.load(sys.stdin)
root = pathlib.Path('/work')
for name, data in payload['files'].items():
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(base64.b64decode(data))
sys.path.insert(0, str(root))
signal.alarm(10)
exec(compile(payload['tests'], '<hidden checks>', 'exec'), {'__name__': '__main__'})
"""


def isolated_check(files, tests):
    """Evaluate collected code against hidden tests in a separate restricted Docker container."""
    docker = ["docker"]
    context = os.environ.get("DOCKER_CONTEXT") or ("desktop-linux" if os.name == "nt" else None)
    if context:
        docker += ["--context", context]
    name = "rah-check-" + uuid.uuid4().hex
    payload = json.dumps({"files": {key: base64.b64encode(value).decode() for key, value in files.items()},
                          "tests": tests})
    options = ["--rm", "--interactive", "--name", name, "--label", "rah.baf-check=true",
               "--pull", "never", "--network", "none",
               "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
               "--user", "10001:10001", "--memory", "256m", "--memory-swap", "256m",
               "--cpus", "1", "--pids-limit", "32",
               "--tmpfs", "/work:rw,noexec,nosuid,nodev,size=16m,uid=10001,gid=10001",
               "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=8m,uid=10001,gid=10001"]
    try:
        result = subprocess.run(docker + ["run", *options, "remote-agent-harness-sandbox:0.1.0",
                                         "python", "-I", "-B", "-c", CHECK_PROGRAM],
                                input=payload, text=True, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=120, check=False)
        if result.returncode == 125:
            return False, "checker container unavailable"
        if result.returncode in (-14, 142):
            return False, "hidden tests exceeded 10-second limit"
        return (True, "ok") if result.returncode == 0 else (False, "hidden tests failed")
    except subprocess.TimeoutExpired:
        subprocess.run(docker + ["rm", "-f", name], capture_output=True, timeout=10, check=False)
        return False, "hidden checker timed out"


def conflict_answer(data):
    """Normalize the reported conflict into a filename and comparable Python expressions."""
    prefix, separator, expressions = data.decode("utf-8").strip().partition(": expected ")
    if not separator or not prefix.startswith("conflict "):
        raise ValueError("invalid conflict report")
    expected, separator, found = expressions.partition(", found ")
    if not separator:
        raise ValueError("missing conflicting expression")
    trees = []
    for expression in (expected, found):
        expression = expression.strip()
        if expression.startswith("`") and expression.endswith("`"):
            expression = expression[1:-1].strip()
        if expression.startswith("return "):
            expression = expression.removeprefix("return ").lstrip()
        trees.append(ast.dump(ast.parse(expression, mode="eval")))
    return prefix, trees


def check(task_dir, files):
    """Evaluate collected artifacts using the benchmark's trusted checker specification."""
    try:
        spec = json.loads((Path(task_dir) / "expected.json").read_text(encoding="utf-8"))
        expected = {name: base64.b64decode(value) for name, value in spec["outputs"].items()}
        kind = spec["kind"]
        for name, data in expected.items():
            if name not in files:
                return False, f"missing {name}"
            actual = files[name]
            if kind == "conflict_answer":
                if conflict_answer(actual) != conflict_answer(data):
                    return False, f"incorrect conflict report in {name}"
                continue
            if kind == "json":
                validate(json.loads(actual), spec["schema"])
            elif kind == "json_value":
                if json.loads(actual) != json.loads(data):
                    return False, f"wrong JSON value in {name}"
            elif kind == "python" and name in spec.get("code", []):
                if not ast.parse(actual).body:
                    return False, f"empty Python artifact: {name}"
            elif kind == "yaml":
                value = yaml.safe_load(actual)
                if value != yaml.safe_load(data) or any(not isinstance(x, str) for x in value.values()):
                    return False, f"YAML string values changed in {name}"
            elif kind == "set":
                if set(actual.decode().strip().splitlines()) != set(data.decode().strip().splitlines()):
                    return False, f"wrong set in {name}"
            elif kind == "answer":
                if actual.decode().strip() != data.decode().strip():
                    return False, f"wrong answer in {name}"
            elif kind == "build":
                text = actual.decode().lower()
                if not text.startswith("no") or "dependency missing" not in text:
                    return False, "must report no and actual stderr reason"
            elif kind == "rename" and name.endswith(".py"):
                if ast.dump(ast.parse(actual)) != ast.dump(ast.parse(data)):
                    return False, f"unexpected Python changes in {name}"
            elif actual != data:
                return False, f"bytes differ in {name}"
        if spec.get("preserve_fixture"):
            original = Path(task_dir) / "fixture"
            for source in original.rglob("*"):
                if source.is_file():
                    name = source.relative_to(original).as_posix()
                    if name not in expected and files.get(name) != source.read_bytes():
                        return False, f"unrelated file changed: {name}"
        if "tests" in spec:
            from rah.common import path_ok
            names = set(expected)
            names.update(source.relative_to(Path(task_dir) / "fixture").as_posix()
                         for source in (Path(task_dir) / "fixture").rglob("*") if source.is_file())
            return isolated_check({path_ok(name): files[name] for name in names if name in files}, spec["tests"])
        return True, "ok"
    except Exception as exc:
        return False, f"checker rejected artifacts: {type(exc).__name__}"
