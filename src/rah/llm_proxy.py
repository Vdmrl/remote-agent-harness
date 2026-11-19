import json
import os
import httpx
from fastapi import HTTPException
from rah.common import MAX_BODY, app_for, error
from rah.protocol import DECISION_SCHEMA, decision

app = app_for("llm-proxy")


@app.post("/v0/decision")
def infer(body: dict):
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
        while True:
            with httpx.stream("POST", url, headers=auth, json=payload, timeout=120) as response:
                if response.status_code == 400 and response_format == "json_schema":
                    response_format = "json_object"
                    payload["response_format"] = {"type": "json_object"}
                    continue
                if response.is_error:
                    raise HTTPException(502, error("model", "provider inference failed", "provider_http_error"))
                data = bytearray()
                for chunk in response.iter_bytes():
                    data.extend(chunk)
                    if len(data) > MAX_BODY:
                        raise HTTPException(502, error("model", "provider response too large", "provider_response_limit"))
                result = json.loads(data)
                break
        content = result["choices"][0]["message"]["content"].strip()
        lines = content.splitlines()
        if len(lines) >= 3 and lines[0].strip().lower() in {"```json", "```"} and lines[-1].strip() == "```":
            content = "\n".join(lines[1:-1])
        value = json.loads(content)
        decision(value)
        usage = result.get("usage")
        return {"decision": value, "model": result.get("model", model), "provider": provider,
                "synthetic": False, "usage": usage if isinstance(usage, dict) else {}}
    except HTTPException:
        raise
    except httpx.HTTPError as exc:
        raise HTTPException(502, error("model", "provider transport failed", "provider_transport")) from exc
    except json.JSONDecodeError as exc:
        raise HTTPException(502, error("model", "provider returned invalid JSON", "provider_response_json")) from exc
    except Exception as exc:
        raise HTTPException(502, error("model", "provider structured decision failed", "provider_decision_invalid")) from exc
