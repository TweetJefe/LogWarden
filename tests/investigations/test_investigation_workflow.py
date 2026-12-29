import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from logwarden.evidence.code import CodeContext, CodeLocation
from logwarden.evidence.items import ApiEvidence, GitEvidence
from logwarden.evidence.schemas import GitContext
from logwarden.investigations import workflow
from logwarden.investigations.agents.contracts import AgentStatus, Analyst, ApiAnalysisDraft, CodeAnalysisDraft, GitAnalysisDraft
from logwarden.investigations.exceptions import DailyCostLimitExceeded, ProviderQuotaError, ReportGenerationError
from logwarden.services.schemas import DeploymentCreate
from tests.support.reports import draft, snapshot, synthesis

pytestmark = pytest.mark.anyio


@pytest.fixture
def evidence():
    logs = snapshot([("ERROR", "database timeout")])
    line, = logs.lines
    line.raw_line = json.dumps({**json.loads(line.raw_line), "stack_trace": 'File "private/db.py", line 12, in acquire'})
    commit = GitEvidence(commit_sha="b" * 40, summary="Change pool size", committed_at=logs.window_start)
    logs.git_context = GitContext(
        git_repository="billing", deployment=DeploymentCreate(commit_sha=commit.commit_sha, deployed_at=logs.window_start),
    )
    request = ApiEvidence(
        request_id="line-1", line_number=1, timestamp=logs.window_start,
        method="GET", route="/billing", status_code=500,
    )
    return logs, commit, request


def code_context(logs, commit):
    return CodeContext(
        commit_sha=commit.commit_sha, deployed_at=logs.window_start, status="available",
        locations=(CodeLocation(
            path="private/db.py", line_number=12, start_line=12, end_line=12,
            log_line_numbers=(1,), preview=("return pool.wait()",),
        ),),
    )


@pytest.mark.parametrize("first", [Analyst.GIT, Analyst.API])
async def test_parallel_analysts_join_once_in_either_completion_order(evidence, first, monkeypatch):
    logs, commit, request = evidence
    rendezvous = asyncio.Barrier(2)
    released = asyncio.Event()
    calls = []
    finished = []
    inputs = {}
    finalized = []
    finalize = workflow.finalize

    def record_finalize(state):
        finalized.append(state.results)
        return finalize(state)

    monkeypatch.setattr(workflow, "finalize", record_finalize)

    async def analyze_logs(lines):
        calls.append(Analyst.LOG)
        return draft(1)

    async def meet(agent, payload):
        calls.append(agent)
        inputs[agent] = json.loads(payload)
        await rendezvous.wait()
        if agent == first:
            released.set()
        else:
            await released.wait()
        finished.append(agent)

    async def git(payload):
        await meet(Analyst.GIT, payload)
        return GitAnalysisDraft(
            summary="Recent change", next_steps=["Check release"],
            hypotheses=[dict(explanation="Pool size", confidence="low", commit_shas=[commit.commit_sha])],
        )

    async def api(payload):
        await meet(Analyst.API, payload)
        return ApiAnalysisDraft(
            summary="HTTP failures", next_steps=["Inspect metrics"],
            hypotheses=[dict(explanation="Billing failure", confidence="medium", line_numbers=[1])],
        )

    async with asyncio.timeout(5):
        state = await workflow.run_investigation(
            logs, analyze_logs, git_evidence=(commit,), git_analyzer=git, api_evidence=(request,), api_analyzer=api,
        )

    assert calls[0] == Analyst.LOG
    assert sorted(calls) == [Analyst.API, Analyst.GIT, Analyst.LOG]
    assert finished[0] == first
    assert inputs[Analyst.GIT]["log_summary"] == draft(1).summary
    assert set(inputs[Analyst.API]) == {"http_errors"}
    assert finalized == [state.results]
    assert [item.agent for item in state.results] == [Analyst.API, Analyst.GIT, Analyst.LOG]
    assert all(item.status == AgentStatus.COMPLETED for item in state.results)
    assert [item.findings[0].evidence_ids for item in state.results] == [
        (request.reference,), (commit.reference,), ("log:1",),
    ]
    assert state.require_report().summary == draft(1).summary


@pytest.mark.parametrize("git_enabled", [False, True])
@pytest.mark.parametrize("api_enabled", [False, True])
@pytest.mark.parametrize("code_enabled", [False, True])
async def test_join_only_waits_for_enabled_branches_even_without_evidence(git_enabled, api_enabled, code_enabled):
    unused = AsyncMock()
    state = await workflow.run_investigation(
        snapshot([("ERROR", "timeout")]), AsyncMock(return_value=draft(1)),
        git_analyzer=unused if git_enabled else None, api_analyzer=unused if api_enabled else None,
        code_analyzer=unused if code_enabled else None,
    )
    expected = {Analyst.LOG: AgentStatus.COMPLETED}
    if git_enabled:
        expected[Analyst.GIT] = AgentStatus.SKIPPED
    if api_enabled:
        expected[Analyst.API] = AgentStatus.SKIPPED
    if code_enabled:
        expected[Analyst.CODE] = AgentStatus.SKIPPED
    assert {item.agent: item.status for item in state.results} == expected
    assert state.require_report().analyzed_line_numbers == [1]
    unused.assert_not_awaited()


@pytest.mark.parametrize("failed", [Analyst.GIT, Analyst.API])
async def test_optional_failure_preserves_sibling_and_report(evidence, failed, caplog):
    logs, commit, request = evidence
    failed_call = asyncio.Event()

    async def fail(payload):
        failed_call.set()
        raise RuntimeError("private provider response")

    async def succeed(payload):
        await failed_call.wait()
        model = ApiAnalysisDraft if failed == Analyst.GIT else GitAnalysisDraft
        return model(summary="Success", hypotheses=[], next_steps=["Check metrics"])

    async with asyncio.timeout(5):
        state = await workflow.run_investigation(
            logs, AsyncMock(return_value=draft(1)),
            git_evidence=(commit,), git_analyzer=fail if failed == Analyst.GIT else succeed,
            api_evidence=(request,), api_analyzer=fail if failed == Analyst.API else succeed,
        )
    assert {item.agent: item.status for item in state.results} == {
        agent: AgentStatus.FAILED if agent == failed else AgentStatus.COMPLETED
        for agent in (Analyst.LOG, Analyst.GIT, Analyst.API)
    }
    assert state.require_report().summary == draft(1).summary
    assert "private provider response" not in state.model_dump_json()
    assert "private provider response" not in caplog.text


async def test_optional_budget_exhaustion_preserves_ai_report(evidence):
    logs, commit, _ = evidence
    state = await workflow.run_investigation(
        logs, AsyncMock(return_value=draft(1)), local_fallback=True,
        git_evidence=(commit,), git_analyzer=AsyncMock(side_effect=DailyCostLimitExceeded(retry=False)),
    )
    assert state.fallback_reason is None
    assert state.final_report.assessment == "hypotheses"
    assert state.require_report().summary == draft(1).summary
    assert state.final_report.sections[1].status == "skipped"


@pytest.mark.parametrize("blocked", [Analyst.GIT, Analyst.API, Analyst.CODE])
async def test_quota_in_optional_branch_skips_synthesis_but_keeps_other_findings(evidence, blocked):
    logs, commit, request = evidence
    git = GitAnalysisDraft(
        summary="Change", next_steps=["Check deploy"],
        hypotheses=[dict(explanation="Pool size", confidence="low", commit_shas=[commit.commit_sha])],
    )
    api = ApiAnalysisDraft(
        summary="HTTP failures", next_steps=["Inspect metrics"],
        hypotheses=[dict(explanation="Billing failure", confidence="medium", line_numbers=[1])],
    )
    denied = AsyncMock(side_effect=ProviderQuotaError(429))
    synthesize = AsyncMock()
    state = await workflow.run_investigation(
        logs, AsyncMock(return_value=draft(1)), local_fallback=True, root_cause_analyzer=synthesize,
        git_evidence=(commit,), git_analyzer=denied if blocked == Analyst.GIT else AsyncMock(return_value=git),
        api_evidence=(request,), api_analyzer=denied if blocked == Analyst.API else AsyncMock(return_value=api),
        code_context=code_context(logs, commit), code_analyzer=denied if blocked == Analyst.CODE else None,
    )
    synthesize.assert_not_awaited()
    assert state.root_cause_analysis.status == "skipped"
    assert state.fallback_reason is None and state.final_report.assessment == "hypotheses"
    assert sum(bool(result.findings) for result in state.results) == len(state.results) - 1
    limited, = [result for result in state.results if result.quota_limited]
    assert limited.agent == blocked and "429" in limited.summary
    assert "quota_limited" not in limited.model_dump()


async def test_quota_at_synthesis_keeps_both_validated_sections(evidence):
    logs, commit, _ = evidence
    git = GitAnalysisDraft(
        summary="Change", next_steps=["Inspect release"],
        hypotheses=[dict(explanation="Pool size", confidence="low", commit_shas=[commit.commit_sha])],
    )
    state = await workflow.run_investigation(
        logs, AsyncMock(return_value=draft(1)), local_fallback=True,
        git_evidence=(commit,), git_analyzer=AsyncMock(return_value=git),
        root_cause_analyzer=AsyncMock(side_effect=ProviderQuotaError(402)),
    )
    assert state.fallback_reason is None and state.root_cause_analysis.status == "failed"
    assert "402" in state.root_cause_analysis.summary
    assert {section.source for section in state.final_report.sections if section.findings} == {"git", "log"}


async def test_rejected_log_result_prevents_optional_calls(evidence):
    logs, commit, request = evidence
    unused = AsyncMock()
    with pytest.raises(ReportGenerationError, match="outside"):
        await workflow.run_investigation(
            logs, AsyncMock(return_value=draft(99)), local_fallback=True,
            git_evidence=(commit,), git_analyzer=unused, api_evidence=(request,), api_analyzer=unused,
        )
    unused.assert_not_awaited()


async def test_cancellation_stops_both_branches(evidence):
    logs, commit, request = evidence
    started = asyncio.Barrier(3)
    stopped = []

    async def wait(payload):
        try:
            await started.wait()
            await asyncio.Event().wait()
        finally:
            stopped.append(payload)

    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        task = group.create_task(workflow.run_investigation(
            logs, AsyncMock(return_value=draft(1)),
            git_evidence=(commit,), git_analyzer=wait, api_evidence=(request,), api_analyzer=wait,
        ))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert len(stopped) == 2


async def test_three_parallel_branches_join_before_synthesis_and_keep_source_local(evidence):
    logs, commit, request = evidence
    barrier = asyncio.Barrier(3)
    received = {}

    async def git(payload):
        received["git"] = payload
        await barrier.wait()
        return GitAnalysisDraft(summary="Change", hypotheses=[], next_steps=["Check deploy"])

    async def api(payload):
        received["api"] = payload
        await barrier.wait()
        return ApiAnalysisDraft(summary="Failure", hypotheses=[], next_steps=["Compare requests"])

    async def code(payload):
        received["code"] = payload
        await barrier.wait()
        return CodeAnalysisDraft(
            summary="Pool wait", next_steps=["Inspect timeouts"],
            hypotheses=[dict(explanation="Pool contention", confidence="low", citations=[dict(snippet_id=1, line_number=12)])],
        )

    compare = AsyncMock(return_value=synthesis("log-1", "code-1"))
    async with asyncio.timeout(5):
        state = await workflow.run_investigation(
            logs, AsyncMock(return_value=draft(1)), git_evidence=(commit,), git_analyzer=git,
            api_evidence=(request,), api_analyzer=api, code_context=code_context(logs, commit), code_analyzer=code,
            root_cause_analyzer=compare,
        )
    compare.assert_awaited_once()
    received["investigator"], = compare.await_args.args
    assert {key for key, text in received.items() if "pool.wait()" in text} == {"code"}
    assert json.loads(received["code"])["log_summary"] == draft(1).summary
    assert "private/" not in received["code"] and "pool.wait()" not in state.model_dump_json()
    assert len(state.final_report.sections) == 5
    assert all(section.status == AgentStatus.COMPLETED for section in state.final_report.sections)
    reference = f"code:{commit.commit_sha}:1:12"
    assert state.root_cause_analysis.findings[0].evidence_ids == ("log:1", reference)
    assert state.for_agent(Analyst.CODE).evidence[0].reference == reference


async def test_code_agent_can_run_without_git_agent_and_fail_independently(evidence, caplog):
    logs, commit, _ = evidence
    analyze = AsyncMock(side_effect=RuntimeError("private source"))
    state = await workflow.run_investigation(
        logs, AsyncMock(return_value=draft(1)), code_context=code_context(logs, commit), code_analyzer=analyze,
    )
    analyze.assert_awaited_once()
    assert {item.agent: item.status for item in state.results} == {"log": "completed", "code": "failed"}
    assert "private source" not in state.model_dump_json() + caplog.text
    assert state.require_report().summary == draft(1).summary


async def test_log_fallback_does_not_send_code(evidence):
    logs, commit, _ = evidence
    analyze = AsyncMock()
    state = await workflow.run_investigation(
        logs, AsyncMock(side_effect=ProviderQuotaError(429)), code_context=code_context(logs, commit),
        code_analyzer=analyze, local_fallback=True,
    )
    analyze.assert_not_awaited()
    assert state.fallback_reason is not None
    assert [section.source for section in state.final_report.sections] == ["log"]
