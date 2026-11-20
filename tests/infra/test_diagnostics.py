import contextlib
import json

import httpx
import pytest
from fastapi import HTTPException

from rah import harness, llm_proxy
from rah.common import error


def test_proxy_http_error_discards_provider_message(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "http")
    monkeypatch.setenv("LLM_PROVIDER_URL", "http://provider/v1/chat/completions")

    @contextlib.contextmanager
    def response(*args, **kwargs):
        yield httpx.Response(502, json={"error": {"message": "SECRET"}})

    monkeypatch.setattr(llm_proxy.httpx, "stream", response)
    sleeps = []
    monkeypatch.setattr(llm_proxy.time, "sleep", sleeps.append)
    with pytest.raises(HTTPException) as caught:
        llm_proxy.infer({"messages": []})
    assert caught.value.detail["error"]["code"] == "provider_http_error"
    assert "SECRET" not in json.dumps(caught.value.detail)
    assert sleeps == [1, 2]


@pytest.mark.parametrize("failures,expected_sleeps", [
    ([httpx.Response(503), httpx.Response(429, headers={"Retry-After": "3"})], [1, 3]),
    ([httpx.ReadTimeout("timeout"), httpx.Response(200, text="not JSON")], [1, 2]),
    ([httpx.Response(200, json={"choices": [{"message": {"content": "not JSON"}}]})], [1]),
])
def test_proxy_recovers_after_transient_failures(monkeypatch, failures, expected_sleeps):
    monkeypatch.setenv("LLM_PROVIDER", "http")
    monkeypatch.setenv("LLM_PROVIDER_URL", "https://provider/v1")
    value = {"kind": "final", "tool": "none", "args": "{}", "text": "done"}
    success = httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(value)}}]})
    responses = iter([*failures, success])
    sleeps = []

    @contextlib.contextmanager
    def response(*args, **kwargs):
        item = next(responses)
        if isinstance(item, Exception):
            raise item
        yield item

    monkeypatch.setattr(llm_proxy.httpx, "stream", response)
    monkeypatch.setattr(llm_proxy.time, "sleep", sleeps.append)
    assert llm_proxy.infer({"messages": []})["decision"] == value
    assert sleeps == expected_sleeps


@pytest.mark.parametrize("bad_content", [
    "not JSON",
    json.dumps({"kind": "tool", "tool": "list", "args": "", "text": ""}),
])
def test_proxy_falls_back_and_normalizes_native_args(monkeypatch, bad_content):
    monkeypatch.setenv("LLM_PROVIDER", "http")
    monkeypatch.setenv("LLM_PROVIDER_URL", "https://provider/v1")
    monkeypatch.setenv("LLM_RESPONSE_FORMAT", "json_schema")
    formats = []

    @contextlib.contextmanager
    def response(method, url, *, headers, json, timeout):
        formats.append(json["response_format"]["type"])
        content = bad_content if len(formats) == 1 else '{"kind":"tool","tool":"read","args":{"path":"sales.csv"},"text":""}'
        yield httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    monkeypatch.setattr(llm_proxy.httpx, "stream", response)
    monkeypatch.setattr(llm_proxy.time, "sleep", lambda _: None)
    result = llm_proxy.infer({"messages": []})
    assert result["decision"]["tool"] == "read"
    assert json.loads(result["decision"]["args"]) == {"path": "sales.csv"}
    assert formats == ["json_schema", "json_object"]


@pytest.mark.parametrize("status,headers", [(401, {}), (403, {}), (429, {"Retry-After": "600"})])
def test_proxy_does_not_retry_unrecoverable_requests(monkeypatch, status, headers):
    monkeypatch.setenv("LLM_PROVIDER", "http")
    monkeypatch.setenv("LLM_PROVIDER_URL", "https://provider/v1")
    calls = []
    sleeps = []

    @contextlib.contextmanager
    def response(*args, **kwargs):
        calls.append(status)
        yield httpx.Response(status, headers=headers)

    monkeypatch.setattr(llm_proxy.httpx, "stream", response)
    monkeypatch.setattr(llm_proxy.time, "sleep", sleeps.append)
    with pytest.raises(HTTPException) as caught:
        llm_proxy.infer({"messages": []})
    assert caught.value.detail["error"]["code"] == "provider_http_error"
    assert calls == [status] and not sleeps


@pytest.mark.parametrize("url_suffix, mode, formats", [
    ("/v1", None, ["json_schema", "json_object"]),
    ("/v1/", "json_object", ["json_object"]),
    ("/custom/chat/completions", "none", [None]),
])
def test_http_provider_formats_and_usage(monkeypatch, url_suffix, mode, formats):
    monkeypatch.setenv("LLM_PROVIDER", "http")
    monkeypatch.setenv("LLM_PROVIDER_URL", "https://provider" + url_suffix)
    if mode is None:
        monkeypatch.delenv("LLM_RESPONSE_FORMAT", raising=False)
    else:
        monkeypatch.setenv("LLM_RESPONSE_FORMAT", mode)
    usage = {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15}
    value = {"kind": "final", "tool": "none", "args": "{}", "text": "done"}
    requests = []

    @contextlib.contextmanager
    def response(method, url, *, headers, json, timeout):
        assert method == "POST"
        expected_path = url_suffix if url_suffix.endswith("completions") else "/v1/chat/completions"
        assert url == "https://provider" + expected_path
        requested_format = json.get("response_format", {}).get("type")
        requests.append(requested_format)
        if requested_format == "json_schema":
            yield httpx.Response(400)
        else:
            yield httpx.Response(200, json={
                "choices": [{"message": {"content": content}}],
                "usage": usage,
            })

    content = "```json\n" + json.dumps(value) + "\n```"
    monkeypatch.setattr(llm_proxy.httpx, "stream", response)
    result = llm_proxy.infer({"messages": []})
    assert requests == formats
    assert result["decision"] == value and result["usage"] == usage


def test_terminal_trace_only_retains_known_diagnostic_codes():
    for supplied, expected in [("provider_http_error", "provider_http_error"), ("SECRET", None), ({"SECRET": "value"}, None)]:
        session = {"cancelled": False, "events": [], "result": None}
        operation = {"state": "running", "request_id": "one"}
        harness.finish(session, operation, {"outcome": "failed", "error": {"type": "model", "code": supplied, "message": "SECRET"}})
        assert session["events"][0]["data"]["error_code"] == expected
        assert "SECRET" not in json.dumps(session["events"])
        assert error("model", "safe", supplied)["error"].get("code") == expected
