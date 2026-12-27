import asyncio
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from logwarden.evidence.code import CodeContext, CodeLocation
from logwarden.evidence.git_diff import DeploymentDiff, DiffHunk, FileChange
from logwarden.evidence.items import GitEvidence
from logwarden.investigations.agents.contracts import (
    AgentInput,
    AgentStatus,
    Analyst,
    GitAnalysisDraft,
    GitHypothesis,
    InvestigationContext,
)
from logwarden.investigations.agents.git_analyst import MAX_GIT_PAYLOAD_BYTES, GitAnalystAgent
from logwarden.investigations.exceptions import ReportGenerationError


pytestmark = pytest.mark.anyio
NOW = datetime(2026, 1, 2, tzinfo=UTC)
SHA = "a" * 40
SECOND_SHA = "b" * 64
SUMMARY = "Connection pool timeout"


def commit(sha=SHA, title="Update pool settings", when=NOW):
    return GitEvidence(commit_sha=sha, summary=title, committed_at=when)


def agent_input(*items, agent=Analyst.GIT):
    return AgentInput(
        context=InvestigationContext(
            investigation_id=uuid4(), incident_id=uuid4(), service_name="private-service",
            window_start=NOW - timedelta(minutes=5), window_end=NOW + timedelta(minutes=5),
        ),
        agent=agent, evidence=items,
    )


def draft(*shas):
    return GitAnalysisDraft(
        summary="Check pool settings",
        hypotheses=[GitHypothesis(
            explanation="Pool size may be lower", confidence="low", commit_shas=shas,
        )] if shas else [],
        next_steps=["Check deployment revision"],
    )


async def test_commit_references_and_minimal_model_input():
    data = agent_input(commit(), commit(SECOND_SHA), commit("c" * 40, "password=private"))
    analyze = AsyncMock(return_value=draft(SECOND_SHA, SHA, SECOND_SHA))
    result = await GitAnalystAgent(analyze).run(data, log_summary=SUMMARY)
    analyze.assert_awaited_once()
    payload = json.loads(analyze.await_args.args[0])
    assert set(payload) == {"log_summary", "incident_at", "commits"}
    assert payload["log_summary"] == SUMMARY and datetime.fromisoformat(payload["incident_at"]) == NOW
    assert [row["sha"] for row in payload["commits"]] == [SHA, SECOND_SHA]
    assert all(set(row) == {"sha", "subject", "committed_at"} for row in payload["commits"])
    assert "private" not in analyze.await_args.args[0]
    assert result.investigation_id == data.context.investigation_id and result.agent == Analyst.GIT
    assert result.status == AgentStatus.COMPLETED
    assert result.findings[0].evidence_ids == ("git:" + SECOND_SHA, "git:" + SHA)
    assert result.next_steps == ("Check deployment revision",)
    result.validate_for(data)


@pytest.mark.parametrize("items,summary", [
    ([], SUMMARY),
    ([commit()], None),
    ([commit()], "Authorization: Bearer private"),
    ([commit(when=NOW + timedelta(seconds=1))], SUMMARY),
    ([commit(when=None)], SUMMARY),
    ([commit(title="[subject omitted]")], SUMMARY),
    ([commit(title="password=private")], SUMMARY),
])
async def test_missing_or_filtered_input_skips_model(items, summary):
    analyze = AsyncMock()
    result = await GitAnalystAgent(analyze).run(agent_input(*items), log_summary=summary)
    assert result.status == AgentStatus.SKIPPED and result.findings == ()
    analyze.assert_not_awaited()


async def test_invalid_source_fails_before_network():
    analyze = AsyncMock()
    with pytest.raises(ValueError, match="Git analyst"):
        await GitAnalystAgent(analyze).run(agent_input(agent=Analyst.LOG), log_summary=SUMMARY)
    analyze.assert_not_awaited()


async def test_unknown_or_filtered_sha_invalidates_all_findings():
    data = agent_input(commit(), commit(SECOND_SHA, "token=private"))
    for other in (SECOND_SHA, "c" * 40):
        result = await GitAnalystAgent(AsyncMock(return_value=draft(SHA, other))).run(data, log_summary=SUMMARY)
        assert result.status == AgentStatus.FAILED and not result.findings
        assert other not in result.model_dump_json()


async def test_budget_excludes_commits_from_prompt_and_allowed_references():
    commits = [commit(f"{index:040x}", "界" * 240) for index in range(20)]
    analyze = AsyncMock(return_value=draft(commits[-1].commit_sha))
    result = await GitAnalystAgent(analyze).run(agent_input(*commits), log_summary=SUMMARY)
    payload = analyze.await_args.args[0]
    assert len(payload.encode("utf-8")) <= MAX_GIT_PAYLOAD_BYTES
    assert 0 < len(json.loads(payload)["commits"]) < 20
    assert commits[-1].commit_sha not in payload
    assert result.status == AgentStatus.FAILED and not result.findings


async def test_no_supported_links_is_a_valid_analysis():
    result = await GitAnalystAgent(AsyncMock(return_value=draft())).run(agent_input(commit()), log_summary=SUMMARY)
    assert result.status == AgentStatus.COMPLETED and not result.findings


@pytest.mark.parametrize("error", [TimeoutError(), ReportGenerationError("private response")])
async def test_optional_analysis_can_fail_without_exposing_provider_details(error):
    result = await GitAnalystAgent(AsyncMock(side_effect=error)).run(agent_input(commit()), log_summary=SUMMARY)
    assert result.status == AgentStatus.FAILED and "private response" not in result.summary


async def test_cancellation_propagates():
    agent = GitAnalystAgent(AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await agent.run(agent_input(commit()), log_summary=SUMMARY)


@pytest.mark.parametrize("changes", [
    {"confidence": "high"},
    {"commit_shas": ()},
    {"commit_shas": (SHA[:12],)},
    {"commit_shas": ("log:17",)},
])
async def test_git_hypothesis_limits(changes):
    fields = dict(explanation="Pool size changed", confidence="medium", commit_shas=[SHA])
    with pytest.raises(ValidationError):
        GitHypothesis.model_validate({**fields, **changes})


def deployment_diff():
    hunk = DiffHunk(old_start=1, removed=1, new_start=1, added=1, preview=("-pool = 10", "+pool = 1"))
    file = FileChange(path="src/db.py", change="modified", hunks=(hunk,))
    return DeploymentDiff(
        base_sha=SECOND_SHA, target_sha=SHA, status="available", files=(file,),
        base_deployed_at=NOW - timedelta(hours=2), target_deployed_at=NOW,
    )


async def test_diff_permits_only_deployed_target_citation_and_bounded_samples():
    diff = deployment_diff()
    data = agent_input(commit(), commit(SECOND_SHA))
    analyze = AsyncMock(return_value=draft(SECOND_SHA))
    result = await GitAnalystAgent(analyze, diff).run(data, log_summary=SUMMARY)
    assert result.status == AgentStatus.FAILED
    payload = json.loads(analyze.await_args.args[0])
    assert [item["sha"] for item in payload["commits"]] == [SHA]
    file, = payload["deployment_diff"]["files"]
    assert file["file"] == "db.py" and file["hunks"][0]["sample"] == ["-pool = 10", "+pool = 1"]
    assert "pool =" not in diff.model_dump_json()
    change = diff.files[0]
    large = diff.model_copy(update={"files": (change.model_copy(update={"hunks": change.hunks * 16}),) * 12})
    analyze = AsyncMock(return_value=draft(SHA))
    result = await GitAnalystAgent(analyze, large).run(data, log_summary=SUMMARY)
    raw = analyze.await_args.args[0]
    assert result.status == AgentStatus.COMPLETED and len(raw.encode("utf-8")) <= MAX_GIT_PAYLOAD_BYTES
    assert json.loads(raw)["deployment_diff"]["truncated"]


async def test_diff_never_substitutes_history_for_empty_or_unlinked_changes():
    diff = deployment_diff()
    analyze = AsyncMock()
    for data, change in (
        (agent_input(commit()), diff.model_copy(update={"files": ()})),
        (agent_input(commit(SECOND_SHA)), diff),
        (agent_input(commit()), diff.model_copy(update={"target_deployed_at": NOW + timedelta(hours=1)})),
    ):
        result = await GitAnalystAgent(analyze, change).run(data, log_summary=SUMMARY)
        assert result.status == AgentStatus.SKIPPED
    analyze.assert_not_awaited()


def source_context(*lines):
    return CodeContext(
        commit_sha=SHA, deployed_at=NOW, status="available",
        locations=(CodeLocation(
            path="private-directory/db.py", line_number=2, start_line=1, end_line=len(lines),
            log_line_numbers=(3, 10), preview=lines,
        ),),
    )


async def test_context_can_be_analyzed_on_first_deployment_without_a_diff():
    code = source_context("def acquire():", "    return pool.get()")
    analyze = AsyncMock(return_value=draft(SHA))
    result = await GitAnalystAgent(analyze, code_context=code).run(agent_input(commit(when=None)), log_summary=SUMMARY)
    assert result.status == AgentStatus.COMPLETED and result.findings[0].evidence_ids == ("git:" + SHA,)
    raw = analyze.await_args.args[0]
    assert "private-directory" not in raw and "log_line_numbers" not in raw and "deployment_diff" not in raw
    snippet, = json.loads(raw)["code_context"]["snippets"]
    assert snippet["file"] == "db.py" and snippet["line_number"] == 2 and snippet["lines"][1] == "    return pool.get()"


async def test_unrelated_or_sensitive_snippets_are_never_sent():
    code = source_context("one", "hidden_source()")
    for excluded in (
        code.model_copy(update={"commit_sha": SECOND_SHA}),
        code.model_copy(update={"deployed_at": NOW + timedelta(hours=1)}),
        source_context("hidden_source()", "password = 'example'"),
        source_context("hidden_source()", "normal()").model_copy(update={"status": "unavailable"}),
    ):
        analyze = AsyncMock(return_value=draft(SHA))
        agent = GitAnalystAgent(analyze, deployment_diff(), excluded)
        await agent.run(agent_input(commit(), commit(SECOND_SHA)), log_summary=SUMMARY)
        raw = analyze.await_args.args[0]
        assert "code_context" not in raw and "hidden_source" not in raw and "deployment_diff" in raw


async def test_diff_and_source_share_existing_byte_budget():
    code = source_context(*("\u754c" * 140 for _ in range(7)))
    code = code.model_copy(update={"locations": code.locations * 8})
    analyze = AsyncMock(return_value=draft(SHA))
    result = await GitAnalystAgent(analyze, deployment_diff(), code).run(agent_input(commit()), log_summary=SUMMARY)
    raw = analyze.await_args.args[0]
    assert result.status == AgentStatus.COMPLETED and len(raw.encode("utf-8")) <= MAX_GIT_PAYLOAD_BYTES
    payload = json.loads(raw)
    assert payload["deployment_diff"]["files"] and 0 < len(payload["code_context"]["snippets"]) < 8
