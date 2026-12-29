import json
from pathlib import Path
from uuid import uuid4

import httpx

REPORT_MODEL = "openai/gpt-4o-mini"
INVALID_CITATION_MODEL = "openai/gpt-4o"
INVALID_CODE_MODEL = "vendor/invalid-code"
ROUTER = "https://openrouter.ai/api/v1"
GATEWAY = "http://127.0.0.1:8081/v1"
OLLAMA = "http://127.0.0.1:11434/v1"
CATALOGS = {
    ROUTER: [
        REPORT_MODEL, INVALID_CITATION_MODEL, INVALID_CODE_MODEL, "vendor/reasoner",
        "vendor/truncated", "vendor/busy:free", "vendor/backup:free",
    ],
    GATEWAY: ["team-logs", "offline"],
    OLLAMA: ["qwen:7b", "qwen:cloud"],
}


def analysis(body):
    prompt, = [json.loads(message["content"]) for message in body["messages"] if message["role"] == "user"]
    if isinstance(prompt, dict) and "findings" in prompt:
        tokens = 400
        available = {row["id"] for row in prompt["findings"]}
        report = {
            "summary": "Pool change and checkout failures may be related",
            "hypotheses": [{
                "explanation": "A smaller pool may have delayed checkout",
                "confidence": "low",
                "finding_ids": [key for key in ("log-1", "git-1", "api-1", "code-1") if key in available],
            }],
            "next_steps": ["Compare pool usage with the deployment timeline"],
        }
    elif isinstance(prompt, dict) and "code_context" in prompt and "commits" not in prompt:
        tokens = 250
        snippet = prompt["code_context"]["snippets"][0]
        line = snippet["start_line"]
        if body["model"] == INVALID_CODE_MODEL:
            line += snippet["lines"].index("")
        report = {
            "summary": "Check the pool limit.",
            "hypotheses": [{
                "explanation": "A low pool limit could delay checkout.",
                "confidence": "low",
                "citations": [{"snippet_id": snippet["snippet_id"], "line_number": line}],
            }],
            "next_steps": ["Compare pool usage to available capacity."],
        }
    elif isinstance(prompt, dict) and "http_errors" in prompt:
        tokens = 300
        report = {
            "summary": "Checkout returned HTTP 500",
            "hypotheses": [{
                "explanation": "The checkout endpoint may depend on an unavailable service",
                "confidence": "low",
                "line_numbers": prompt["http_errors"][0]["line_numbers"],
            }],
            "next_steps": ["Compare traces for checkout"],
        }
    elif isinstance(prompt, dict):
        tokens = 200
        report = {
            "summary": "Check the pool change",
            "hypotheses": [{
                "explanation": "Pool size might affect timeouts",
                "confidence": "low",
                "commit_shas": [prompt["commits"][0]["sha"]],
            }],
            "next_steps": ["Compare the deployed revision"],
        }
    else:
        tokens = 100
        citation = 2 if body["model"] == INVALID_CITATION_MODEL else prompt[0]["line_number"]
        report = {
            "assessment": "hypotheses",
            "summary": "Database timeout observed",
            "hypotheses": [{
                "explanation": "The connection pool may be saturated",
                "confidence": "low",
                "line_numbers": [citation],
            }],
            "next_steps": ["Check connection pool metrics"],
        }
    return report, tokens


async def provider_response(transport, request):
    url = str(request.url)
    body = json.loads(request.content) if request.content else {}
    pending = Path(f"request-{uuid4().hex}.tmp")
    record = {"url": url, "method": request.method, "body": body, "size": len(request.content)}
    record["read_timeout"] = request.extensions.get("timeout", {}).get("read")
    pending.write_text(json.dumps(record), encoding="utf-8")
    pending.replace(pending.with_suffix(".json"))

    base = next((base for base in CATALOGS if url.startswith(base + "/")), None)
    if base is None:
        raise AssertionError(f"Unexpected provider host {request.url.host}")
    path = url.removeprefix(base)
    keys = {ROUTER: "router-test", OLLAMA: "ollama-test", GATEWAY: "gateway-test"}
    key = keys[base]
    if request.method == "GET":
        if request.headers.get("authorization") != f"Bearer {key}":
            return httpx.Response(401)
        if base == ROUTER and path == "/key":
            return httpx.Response(200, json={"data": {"label": "test"}})
        assert path == ("/models/user" if base == ROUTER else "/models")
        return httpx.Response(200, json={"data": [{"id": name} for name in CATALOGS[base]]})

    assert request.method == "POST" and path == "/chat/completions"
    model = body["model"]
    assert model in CATALOGS[base]
    if model in {REPORT_MODEL, INVALID_CITATION_MODEL, INVALID_CODE_MODEL}:
        key = "test-only"
    if model == "team-logs":
        key = "rotated-test"
    if request.headers.get("authorization") != f"Bearer {key}":
        return httpx.Response(401)
    if model == "vendor/busy:free":
        return httpx.Response(429, json={"error": {"message": "busy"}})
    if model == "offline":
        return httpx.Response(503, json={"error": {"message": "internal-provider-detail"}})
    report, tokens = analysis(body)
    usage = {"prompt_tokens": tokens, "completion_tokens": 15, "total_tokens": tokens + 15}
    if base == ROUTER:
        usage["cost"] = 0 if model.endswith(":free") else tokens / 1_000_000
        names = {tool["function"]["name"] for tool in body["tools"]}
        if "search_code" in names:
            name, report = "search_code", {"symbol": "pool_limit"}
        elif "read_code" in names:
            name, report = "read_code", {"match_id": 1}
        else:
            name = body["tools"][0]["function"]["name"]
        function = {"name": name, "arguments": json.dumps(report)}
        message = {"role": "assistant", "tool_calls": [{"id": f"call_{name}", "type": "function", "function": function}]}
        reason = "tool_calls"
        if model == "vendor/truncated":
            reason = "length"
            function["arguments"] = '{"summary": "unfinished'
            limit = body.get("max_completion_tokens", body.get("max_tokens"))
            usage.update(completion_tokens=limit, total_tokens=tokens + limit)
    else:
        message = {"role": "assistant", "content": json.dumps(report)}
        reason = "stop"
    return httpx.Response(200, json={
        "id": "test", "provider": "OpenAI", "object": "chat.completion", "created": 1720000000,
        "usage": usage, "model": model,
        "choices": [{"index": 0, "finish_reason": reason, "message": message}],
    })
