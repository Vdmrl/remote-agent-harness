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


def test_terminal_trace_only_retains_known_diagnostic_codes():
    for supplied, expected in [("provider_http_error", "provider_http_error"), ("SECRET", None), ({"SECRET": "value"}, None)]:
        session = {"cancelled": False, "events": [], "result": None}
        operation = {"state": "running", "request_id": "one"}
        harness.finish(session, operation, {"outcome": "failed", "error": {"type": "model", "code": supplied, "message": "SECRET"}})
        assert session["events"][0]["data"]["error_code"] == expected
        assert "SECRET" not in json.dumps(session["events"])
        assert error("model", "safe", supplied)["error"].get("code") == expected
