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
    with pytest.raises(HTTPException) as caught:
        llm_proxy.infer({"messages": []})
    assert caught.value.detail["error"]["code"] == "provider_http_error"
    assert "SECRET" not in json.dumps(caught.value.detail)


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
