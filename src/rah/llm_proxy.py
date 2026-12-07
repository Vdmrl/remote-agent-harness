"""Translate configured model responses into the harness decision protocol."""

import json
import logging
import os
import time

import httpx
from fastapi import HTTPException

from rah.common import MAX_BODY, app_for, error
from rah.protocol import DECISION_SCHEMA, decision

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 3
REQUEST_BUDGET = 115
RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}
app = app_for("llm-proxy")


def _read_provider_json(response, deadline):
    """Read the upstream JSON envelope under the request deadline and body limit."""
    data = bytearray()
    for chunk in response.iter_bytes():
        if time.monotonic() >= deadline:
            raise httpx.ReadTimeout("provider response exceeded time budget")
        data.extend(chunk)
        if len(data) > MAX_BODY:
            raise HTTPException(502, error("model", "provider response too large", "provider_response_limit"))
    return json.loads(data)


def _decode_message_content(envelope):
    """Decode the message and normalize native tool arguments to the harness format."""
    content = envelope["choices"][0]["message"]["content"].strip()
    lines = content.splitlines()
    if len(lines) >= 3 and lines[0].strip().lower() in {"```json", "```"} and lines[-1].strip() == "```":
        content = "\n".join(lines[1:-1])
    value = json.loads(content)
    if isinstance(value, dict) and isinstance(value.get("args"), dict):
        value["args"] = json.dumps(value["args"], ensure_ascii=False)
    return value


def provider_decision(url, auth, payload, response_format, model):
    """Request one structured decision from the configured upstream with bounded retries."""
    deadline = time.monotonic() + REQUEST_BUDGET
    for attempt in range(1, MAX_ATTEMPTS + 1):
        retry_after = 0
        stage = "HTTP body"
        remaining = deadline - time.monotonic()
        timeout = httpx.Timeout(min(35, remaining), connect=min(5, remaining))
        try:
            with httpx.stream("POST", url, headers=auth, json=payload, timeout=timeout) as response:
                status = response.status_code
                if status == 400 and response_format == "json_schema" and attempt < MAX_ATTEMPTS:
                    response_format = "json_object"
                    payload["response_format"] = {"type": "json_object"}
                    continue
                if response.is_error:
                    logger.warning("LLM upstream HTTP status=%s attempt=%s", status, attempt)
                    failure = error("model", "provider inference failed", "provider_http_error")
                    if status not in RETRYABLE_STATUS:
                        raise HTTPException(502, failure)
                    header = response.headers.get("Retry-After", "")
                    if header.isascii() and header.isdecimal() and len(header) <= 9:
                        retry_after = int(header)
                else:
                    result = _read_provider_json(response, deadline)
                    stage = "message content"
                    value = _decode_message_content(result)
                    stage = "tool args"
                    decision(value)
                    usage = result.get("usage")
                    return {"decision": value, "model": result.get("model", model), "provider": "http",
                            "synthetic": False, "usage": usage if isinstance(usage, dict) else {}}
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError):
            failure = error("model", "provider transport failed", "provider_transport")
        except json.JSONDecodeError:
            logger.warning("LLM upstream invalid JSON in %s attempt=%s format=%s", stage, attempt, response_format)
            failure = error("model", "provider returned invalid JSON", "provider_response_json")
            if stage != "HTTP body" and response_format == "json_schema":
                response_format = "json_object"
                payload["response_format"] = {"type": "json_object"}
        delay = max(2 ** (attempt - 1), retry_after)
        if attempt == MAX_ATTEMPTS or delay >= deadline - time.monotonic():
            raise HTTPException(502, failure)
        time.sleep(delay)


@app.post("/v0/decision")
def infer(body: dict):
    """Serve one mock or upstream model decision using the harness wire format."""
    provider = os.environ.get("LLM_PROVIDER", "mock")
    model = os.environ.get("LLM_MODEL", "deepseek-4.1-flash")
    if provider == "mock":
        replay = body.get("replay")
        step = body.get("step", 0)
        value = replay[step] if replay and step < len(replay) else {"kind": "tool", "tool": "list", "args": "{}", "text": ""} if step == 0 else {"kind": "final", "tool": "none", "args": "{}", "text": "Mock run complete (synthetic; no quality evidence)."}
        decision(value)
        return {"decision": value, "model": "offline-replay" if replay else "offline-mock", "provider": "mock", "synthetic": True, "usage": {}}
    if body.get("replay") is not None:
        raise HTTPException(400, error("model", "replay is forbidden for real providers"))
    if provider != "http":
        raise ValueError("LLM_PROVIDER must be mock or http")
    url = os.environ.get("LLM_PROVIDER_URL", "")
    if not url.startswith(("http://", "https://")):
        raise ValueError("configure LLM_PROVIDER_URL")
    if url.endswith(("/v1", "/v1/")):
        url = url.rstrip("/") + "/chat/completions"
    response_format = os.environ.get("LLM_RESPONSE_FORMAT", "json_schema")
    if response_format not in {"json_schema", "json_object", "none"}:
        raise ValueError("LLM_RESPONSE_FORMAT must be json_schema, json_object, or none")
    payload = {"model": model, "messages": body["messages"]}
    if response_format == "json_schema":
        payload["response_format"] = {"type": "json_schema", "json_schema": {
            "name": "next_decision", "strict": True, "schema": DECISION_SCHEMA,
        }}
    elif response_format == "json_object":
        payload["response_format"] = {"type": "json_object"}
    auth = {"Authorization": "Bearer " + os.environ.get("LLM_API_KEY", ""), "X-Schema-Version": "0"}
    try:
        return provider_decision(url, auth, payload, response_format, model)
    except HTTPException:
        raise
    except httpx.HTTPError as exc:
        raise HTTPException(502, error("model", "provider transport failed", "provider_transport")) from exc
    except Exception as exc:
        raise HTTPException(502, error("model", "provider structured decision failed", "provider_decision_invalid")) from exc
