import asyncio
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from logwarden.evidence.items import ApiEvidence, GitEvidence
from logwarden.evidence.schemas import EvidenceLine, EvidenceResponse
from logwarden.investigations.agents import log_analyst
from logwarden.investigations.agents.contracts import AgentStatus, Analyst, GitAnalysisDraft
from logwarden.investigations.exceptions import ReportGenerationError
from logwarden.investigations.report_input import MAX_PAYLOAD_BYTES, encode_lines, prepare_lines
from logwarden.investigations.state import InvestigationState
from logwarden.investigations.workflow import generate_report, run_investigation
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

    async def respond(self, request):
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

    async def analyze(lines):
        return await log_analyst.analyze_logs(lines, "openai/gpt-4o-mini", SecretStr("test-key"))

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    report = asyncio.run(generate_report(evidence, analyze))
    assert report.hypotheses[0].line_numbers == report.analyzed_line_numbers == [2]


def test_graph_keeps_only_selected_evidence_and_preserves_report_contract():
    evidence = snapshot([("INFO", "password=filtered-value"), ("ERROR", "database timeout")])
    incident_id = uuid4()

    async def analyze(lines):
        assert lines == prepare_lines(evidence)
        return draft()

    state = asyncio.run(run_investigation(evidence, analyze, incident_id=incident_id))
    assert state.context.investigation_id == evidence.investigation_id
    assert state.context.incident_id == incident_id
    assert state.context.service_name == evidence.service_name
    assert (state.context.window_start, state.context.window_end) == (evidence.window_start, evidence.window_end)
    item, = state.evidence
    result, = state.results
    assert item.reference == "log:2"
    assert result.agent == Analyst.LOG and result.status == AgentStatus.COMPLETED
    assert result.findings[0].evidence_ids == (item.reference,)
    assert state.report.model_dump() == {**draft().model_dump(), "analyzed_line_numbers": [2]}
    serialized = state.model_dump_json()
    assert InvestigationState.model_validate_json(serialized) == state
    for excluded in ("filtered-value", "must-stay-local", "app.jsonl", "raw_line"):
        assert excluded not in serialized


def test_filtered_input_records_a_skipped_analyst():
    async def unexpected(lines):
        pytest.fail("Empty input must not trigger analysis")

    state = asyncio.run(run_investigation(snapshot([("ERROR", "password=filtered-value")]), unexpected))
    result, = state.results
    assert result.status == AgentStatus.SKIPPED and result.findings == ()
    assert state.report.assessment == "insufficient_evidence" and not state.report.analyzed_line_numbers


@pytest.mark.parametrize("analyzed,cited", [([1, 2], 2), ([2], 1)])
def test_restored_graph_rejects_report_with_unavailable_lines(analyzed, cited):
    async def analyze(lines):
        return draft()

    state = asyncio.run(run_investigation(snapshot([("INFO", "password=filtered"), ("ERROR", "timeout")]), analyze))
    data = state.model_dump()
    data["report"]["analyzed_line_numbers"] = analyzed
    data["report"]["hypotheses"][0]["line_numbers"] = [cited]
    with pytest.raises(ValidationError, match="outside the analyzed evidence"):
        InvestigationState.model_validate(data)


def test_server_error_in_info_log_survives_noisy_sample():
    evidence = snapshot([("INFO", f"Ready {n}") for n in range(30)] + [("INFO", "request failed")])
    line = evidence.lines[-1]
    row = json.loads(line.raw_line)
    line.raw_line = json.dumps({**row, "status_code": "503", "trace_id": "keep-local"})
    selected = prepare_lines(evidence)
    assert len(selected) == 20
    assert selected[-1]["line_number"] == 31 and selected[-1]["status_code"] == 503
    assert "status_code" not in selected[0]
    assert "keep-local" not in encode_lines(selected)
    assert len(encode_lines(selected).encode("utf-8")) <= MAX_PAYLOAD_BYTES


def test_repeated_errors_leave_room_for_other_signals():
    evidence = snapshot([("ERROR", "timeout")] * 28 + [("WARNING", "pool full"), ("ERROR", "upstream reset")])
    selected = prepare_lines(evidence)
    assert [row["line_number"] for row in selected] == [*range(1, 19), 29, 30]


def test_closest_errors_are_selected_and_returned_in_file_order():
    evidence = snapshot([("ERROR", f"failure {n}") for n in range(25)])
    center = evidence.window_start
    evidence.window_start = center - timedelta(minutes=5)
    evidence.window_end = center + timedelta(minutes=5)
    for line in evidence.lines:
        row = json.loads(line.raw_line)
        timestamp = center - timedelta(seconds=25 - line.line_number)
        line.raw_line = json.dumps({**row, "timestamp": timestamp.isoformat()})
    selected = prepare_lines(evidence)
    assert [row["line_number"] for row in selected] == list(range(6, 26))


def test_routine_messages_do_not_displace_repeated_failures():
    evidence = snapshot([("DEBUG", f"step {n}") for n in range(25)] + [("ERROR", "timeout")] * 3)
    selected = prepare_lines(evidence)
    assert [row["line_number"] for row in selected[-3:]] == [26, 27, 28]


def test_graph_keeps_commits_separate_from_log_analysis():
    evidence = snapshot([("ERROR", "database timeout")])
    commit = GitEvidence(commit_sha="b" * 40, summary="Change pool size", committed_at=evidence.window_start)

    async def analyze(lines):
        assert lines == prepare_lines(evidence)
        return draft(1)

    state = asyncio.run(run_investigation(evidence, analyze, git_evidence=(commit,)))
    assert state.for_agent(Analyst.GIT).evidence == (commit,)
    assert state.report.analyzed_line_numbers == [1]
    assert state.results[0].findings[0].evidence_ids == ("log:1",)
    assert InvestigationState.model_validate_json(state.model_dump_json()) == state


def test_git_analysis_failure_preserves_the_log_report():
    evidence = snapshot([("ERROR", "database timeout")])
    commit = GitEvidence(commit_sha="b" * 40, summary="Change pool size", committed_at=evidence.window_start)

    async def analyze(lines):
        return draft(1)

    async def invalid_link(payload):
        return GitAnalysisDraft(
            summary="Check the pool",
            hypotheses=[{"explanation": "May affect the pool", "confidence": "low", "commit_shas": ["c" * 40]}],
            next_steps=["Check release history"],
        )

    state = asyncio.run(run_investigation(evidence, analyze, git_evidence=(commit,), git_analyzer=invalid_link))
    assert {item.agent: item.status for item in state.results} == {
        Analyst.LOG: AgentStatus.COMPLETED, Analyst.GIT: AgentStatus.FAILED,
    }
    assert state.report.model_dump() == {**draft(1).model_dump(), "analyzed_line_numbers": [1]}


def test_filtered_logs_prevent_both_model_calls():
    evidence = snapshot([("ERROR", "password=private")])
    commit = GitEvidence(commit_sha="b" * 40, summary="Change pool size", committed_at=evidence.window_start)

    async def unexpected(payload):
        pytest.fail("No network call expected")

    state = asyncio.run(run_investigation(evidence, unexpected, git_evidence=(commit,), git_analyzer=unexpected))
    assert len(state.results) == 2 and all(r.status == AgentStatus.SKIPPED for r in state.results)
    assert state.report.assessment == "insufficient_evidence"


@pytest.mark.parametrize("with_git", [True, False])
def test_api_failure_preserves_other_findings(with_git):
    evidence = snapshot([("ERROR", "database timeout")])
    error = ApiEvidence(
        request_id="line-1", line_number=1, timestamp=evidence.window_start,
        method="GET", route="/billing", status_code=500,
    )
    commit = GitEvidence(commit_sha="b" * 40, summary="Change pool size", committed_at=evidence.window_start)

    async def analyze(lines):
        return draft(1)

    async def git(payload):
        return GitAnalysisDraft(summary="Review pool change", hypotheses=[], next_steps=["Check release history"])

    async def unavailable(payload):
        raise ReportGenerationError("private response")

    state = asyncio.run(run_investigation(
        evidence, analyze, api_evidence=(error,), api_analyzer=unavailable,
        git_evidence=(commit,) if with_git else (), git_analyzer=git if with_git else None,
    ))
    statuses = {item.agent: item.status for item in state.results}
    assert statuses[Analyst.API] == AgentStatus.FAILED
    assert statuses[Analyst.LOG] == AgentStatus.COMPLETED
    if with_git:
        assert statuses[Analyst.GIT] == AgentStatus.COMPLETED
    assert state.report.analyzed_line_numbers == [1]
    assert "private response" not in state.model_dump_json()
    assert InvestigationState.model_validate_json(state.model_dump_json()) == state
