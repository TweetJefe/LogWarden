import json

import httpx
from pydantic import BaseModel, SecretStr

from logwarden.investigations.agents.prompts import AgentSpec

MODEL = "openai/gpt-4o-mini"
KEY = SecretStr("test-only")


class Analysis(BaseModel):
    summary: str


SPEC = AgentSpec(name="test_analyst_v1", task="Summarize the evidence.", output_type=Analysis, max_tokens=125)


def completion(request, output):
    body = json.loads(request.content)
    name = body["tools"][0]["function"]["name"]
    return httpx.Response(200, json={
        "id": "test", "provider": "OpenAI", "object": "chat.completion", "created": 1720000000,
        "model": body["model"], "choices": [{
            "index": 0, "finish_reason": "tool_calls",
            "message": {"role": "assistant", "tool_calls": [{
                "id": "call_1", "type": "function",
                "function": {"name": name, "arguments": json.dumps(output)},
            }]},
        }],
    })


def responded(request, output, tokens):
    body = completion(request, output).json()
    body["usage"] = {"prompt_tokens": tokens, "completion_tokens": 7, "total_tokens": tokens + 7}
    return httpx.Response(200, json=body)
