import asyncio
import json
from datetime import datetime, timezone
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from logwarden.evidence.schemas import EvidenceLine, EvidenceResponse
from logwarden.integrations.openrouter import openrouter_model
from logwarden.investigations.agents import log_analyst
from logwarden.investigations.agents.log_analyst import ReportGenerationError
from logwarden.investigations.report_input import MAX_PAYLOAD_BYTES, encode_lines, prepare_lines
from logwarden.investigations.workflow import generate_report
from logwarden.reports.schemas import ReportDraft


def snapshot(messages):
    now = datetime.now(timezone.utc)
    return EvidenceResponse(
        investigation_id=uuid4(), service_name="payments", source_path="app.jsonl",
        window_start=now, window_end=now, created_at=now, matched_count=len(messages),
        lines=[
            EvidenceLine(line_number=i, raw_line=json.dumps({
                "timestamp": now.isoformat(), "service_name": "payments", "level": level,
                "message": msg, "private_metadata": "must-stay-local",
            }))
            for i, (level, msg) in enumerate(messages, 1)
        ],
    )


def draft(number=2):
    return ReportDraft(
        assessment="hypotheses", summary="Сервис сообщает о таймауте.",
        hypotheses=[{"explanation": "Возможна задержка ответа БД.", "confidence": "low",
                     "line_numbers": [number]}],
        next_steps=["Проверить время ответа базы."],
    )


def test_limits_actual_wire_payload_and_prioritizes_errors():
    evidence = snapshot([("INFO", "я" * 1000)] * 30 + [("ERROR", "database timeout")])
    selected = prepare_lines(evidence)
    assert selected[-1]["line_number"] == 31
    assert len(selected) <= 20
    assert all(len(line["message"]) <= 600 for line in selected)
    assert len(encode_lines(selected).encode("utf-8")) <= MAX_PAYLOAD_BYTES


def test_empty_or_all_filtered_skips_model():
    async def unexpected(lines):
        pytest.fail("No network call should be made")

    for messages in ([], [("ERROR", "Authorization: Bearer example")]):
        report = asyncio.run(generate_report(snapshot(messages), unexpected))
        assert report.assessment == "insufficient_evidence"
        assert report.analyzed_line_numbers == []


def test_rejects_reference_to_excluded_line():
    async def analyze(lines):
        return draft(1)

    with pytest.raises(ReportGenerationError, match="outside"):
        asyncio.run(generate_report(snapshot([("ERROR", "password=secret"), ("ERROR", "timeout")]), analyze))


def test_openrouter_request_and_graph_report(monkeypatch):
    evidence = snapshot([("ERROR", "Authorization: Bearer my-hidden-value"), ("ERROR", "database timeout")])

    def respond(request):
        assert request.url.host == "openrouter.ai"
        body = json.loads(request.content)
        assert body["model"] == "openai/gpt-4o-mini"
        assert "my-hidden-value" not in request.content.decode()
        assert "must-stay-local" not in request.content.decode()
        assert "database timeout" in request.content.decode()
        tool = body["tools"][0]["function"]["name"]
        return httpx.Response(200, json={
            "id": "test", "provider": "OpenAI", "object": "chat.completion", "created": 1720000000, "model": body["model"],
            "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
                "role": "assistant", "tool_calls": [{"id": "call_1", "type": "function",
                "function": {"name": tool, "arguments": draft().model_dump_json()}}]}}],
        })

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            monkeypatch.setattr(log_analyst, "openrouter_model",
                                lambda name, key, client: openrouter_model(name, key, http))

            async def analyze(lines):
                return await log_analyst.analyze_logs(lines, "openai/gpt-4o-mini", SecretStr("test-key"))

            return await generate_report(evidence, analyze)

    report = asyncio.run(run())
    assert report.hypotheses[0].line_numbers == report.analyzed_line_numbers == [2]
