import json
import subprocess
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import partial
from uuid import uuid4

import httpx
import pytest

from logwarden.core.config import Settings
from logwarden.evidence.schemas import GitContext
from logwarden.evidence.stack_trace import parse_stack_trace
from logwarden.integrations.git import GitClient
from logwarden.investigations.agents.code_analyst import CodeAnalystAgent, analyze_code, code_evidence
from logwarden.investigations.agents.code_tools import CodeToolSource, CodeTools
from logwarden.investigations.agents.contracts import AgentInput, AgentStatus, Analyst, InvestigationContext
from logwarden.investigations.agents.git_analyst import analyze_git
from logwarden.investigations.exceptions import (
    AttemptLimitExceeded, InputSizeLimitExceeded, OutputTokenLimitExceeded, ProviderQuotaError, ReportGenerationError,
)
from logwarden.investigations.metrics import AnalysisTrace, Stage
from logwarden.providers.budgets import ConnectionLimits
from logwarden.services.schemas import DeploymentCreate
from logwarden.workers.fallback import route_analyzer
from tests.agents.provider import agent_model, responded
from tests.support.git_history import build_history

WHEN = datetime(2026, 1, 2, tzinfo=UTC)
DRAFT = {"summary": "Check the pool", "hypotheses": [], "next_steps": ["Compare traces"]}


def client(root, *, snippets=True, enabled=True, **limits):
    return GitClient(Settings(
        _env_file=None, database_url="postgresql://localhost/test", git_source_root=root,
        git_code_tools_enabled=enabled, git_context_include_code=snippets, **limits,
    ))


@pytest.fixture
def source(tmp_path):
    repo = tmp_path / "billing"
    build_history(repo, [(WHEN, "Deploy"), (WHEN + timedelta(minutes=5), "Later")], trees=[
        {
            "src/db.py": b"def acquire():\n    return pool_limit()\n",
            "internal/pool.py": b"def pool_limit():\n    return 32\n",
            "internal/hidden.py": b"def hidden():\n    password = 'omitted'\n",
        },
        {"internal/pool.py": b"def pool_limit(): return 42\n"},
    ])
    sha = subprocess.check_output(["git", "rev-parse", "HEAD~1"], cwd=repo, text=True).strip()
    deployment = DeploymentCreate(commit_sha=sha, deployed_at=WHEN)
    return CodeToolSource(client(tmp_path), GitContext(git_repository="billing", deployment=deployment))


def payload(source):
    return json.dumps({"code_context": {
        "commit_sha": source.context.deployment.commit_sha, "deployed_at": WHEN.isoformat(),
        "snippets": [{"file": "db.py", "lines": ["def acquire():", "    return pool_limit()"]}],
    }})


def provider(monkeypatch, replies):
    calls = []

    async def send(self, request):
        body = json.loads(request.content)
        calls.append(body)
        name, args = replies[len(calls) - 1]
        if name == "limited":
            return httpx.Response(429, json={"error": {"code": 429, "message": "limited"}})
        data = responded(request, args, 20).json()
        data["usage"]["cost"] = 0.001
        call, = data["choices"][0]["message"]["tool_calls"]
        call["function"]["name"] = name
        call["id"] = f"call_{len(calls)}"
        return httpx.Response(200, json=data)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    return calls


def names(body):
    return {tool["function"]["name"] for tool in body["tools"]}


@pytest.mark.anyio
async def test_git_tools_search_then_read_pinned_match_with_per_request_accounting(monkeypatch, source):
    calls = provider(monkeypatch, [
        ("search_code", {"symbol": "pool_limit"}), ("read_code", {"match_id": 1}), ("final_result", DRAFT),
    ])
    trace = AnalysisTrace(max_http_attempts=3, max_output_tokens=1820)
    with trace.measure(Stage.GIT):
        draft = await analyze_git(payload(source), model=agent_model(), source=source)
    assert draft.summary == DRAFT["summary"]
    assert [names(body) for body in calls] == [
        {"search_code", "final_result"}, {"read_code", "final_result"}, {"final_result"},
    ]
    match = json.loads(calls[1]["messages"][-1]["content"])["matches"][0]
    assert match == {"match_id": 1, "file": "pool.py", "line_number": 1, "kind": "function_definition"}
    assert json.loads(calls[2]["messages"][-1]["content"])["lines"] == ["def pool_limit():", "    return 32"]
    assert "internal/" not in json.dumps(calls) and "return 42" not in json.dumps(calls)
    step, = trace.snapshot().steps
    assert step.http_attempts == 3 and step.prompt_version == "git_analyst_v4"
    assert step.output_tokens == step.accounted_output_tokens == 21 and step.input_tokens == 60
    assert step.tool_calls == 2 and step.tool_bytes == source.bytes_used > 0
    assert step.cost.credits == Decimal("0.003")
    assert [item.http_attempt for item in trace.generation_attempts] == [1, 2, 3]


@pytest.mark.anyio
async def test_tool_followup_cannot_bypass_attempt_budget(monkeypatch, source):
    calls = provider(monkeypatch, [("search_code", {"symbol": "pool_limit"})])
    trace = AnalysisTrace(max_http_attempts=1)
    with trace.measure(Stage.GIT), pytest.raises(AttemptLimitExceeded):
        await analyze_git(payload(source), model=agent_model(), source=source)
    assert len(calls) == 1
    step, = trace.snapshot().steps
    assert step.limit_blocked and step.output_tokens == step.accounted_output_tokens == 7


def test_tools_require_both_permissions_and_matching_deployment(source, tmp_path):
    body = payload(source)
    assert not replace(source, client=client(tmp_path, enabled=False)).tools_for(body)
    assert not replace(source, client=client(tmp_path, snippets=False)).tools_for(body)
    assert not source.tools_for(body.replace(source.context.deployment.commit_sha, "a" * 40))
    assert not source.tools_for(body.replace(WHEN.isoformat(), "other"))
    assert not source.tools_for('{"commits":[]}')


@pytest.mark.anyio
@pytest.mark.parametrize("name", ["hidden", "password", "../db.py", "pool.*"])
async def test_search_only_allows_identifiers_in_supplied_preview(source, name):
    tools = CodeTools(source, {"pool_limit"})
    assert await tools.search_code(name) == {"status": "unavailable"}
    assert await tools.read_code(1) == {"status": "unavailable"}


@pytest.mark.anyio
async def test_read_redacts_entire_window_and_disallows_reuse(source):
    tools = CodeTools(source, {"hidden"})
    assert (await tools.search_code("hidden"))["matches"]
    assert await tools.read_code(1) == {"status": "unavailable"}
    assert await tools.search_code("hidden") == {"status": "unavailable"}


@pytest.mark.anyio
async def test_invalid_match_cannot_select_another_file(source):
    tools = CodeTools(source, {"pool_limit"})
    await tools.search_code("pool_limit")
    assert await tools.read_code(0) == {"status": "unavailable"}
    assert await tools.read_code(1) == {"status": "unavailable"}


@pytest.mark.anyio
@pytest.mark.parametrize("enabled", [False, True])
async def test_code_analyst_uses_stack_context_and_optional_tools(monkeypatch, source, tmp_path, enabled):
    source = replace(source, client=client(tmp_path, enabled=enabled))
    trace = parse_stack_trace('File "src/db.py", line 2, in acquire', 17)
    code = source.client.capture_code(source.context, (trace,))
    data = AgentInput(
        context=InvestigationContext(
            investigation_id=uuid4(), service_name="billing", window_start=WHEN, window_end=WHEN,
        ),
        agent=Analyst.CODE, evidence=code_evidence(code),
    )
    replies = [("search_code", {"symbol": "pool_limit"}), ("read_code", {"match_id": 1})] if enabled else []
    replies.append(("final_result", {**DRAFT, "hypotheses": [{
        "explanation": "A low pool limit could increase contention.", "confidence": "low",
        "citations": [{"snippet_id": 1, "line_number": 2}],
    }]}))
    calls = provider(monkeypatch, replies)
    analyst = CodeAnalystAgent(partial(analyze_code, model=agent_model(), source=source), code)
    metrics = AnalysisTrace(max_http_attempts=len(replies))
    with metrics.measure(Stage.CODE) as step:
        result = await analyst.run(data, log_summary="Checkout timed out")
        step.status = result.status
    assert result.status == AgentStatus.COMPLETED
    assert result.findings[0].evidence_ids == (f"code:{code.commit_sha}:1:2",)
    assert ("return 32" in json.dumps(calls)) == enabled
    assert "return 42" not in json.dumps(calls) and "internal/" not in json.dumps(calls)
    assert "pool_limit" not in result.model_dump_json()
    step, = metrics.snapshot().steps
    assert step.stage == Stage.CODE and step.prompt_version == "code_analyst_v1"
    assert step.http_attempts == len(replies) and step.accounted_output_tokens == len(replies) * 7


@pytest.mark.anyio
async def test_code_analyst_refuses_unapproved_source_before_any_request(monkeypatch, source, tmp_path):
    calls = provider(monkeypatch, [])
    model = agent_model()
    body = payload(source)
    with pytest.raises(ReportGenerationError):
        await analyze_code(body, model=model, source=replace(source, client=client(tmp_path, snippets=False)))
    with pytest.raises(ReportGenerationError):
        await analyze_code(body.replace(source.context.deployment.commit_sha, "a" * 40), model=model, source=source)
    assert not calls


@pytest.mark.anyio
@pytest.mark.parametrize("limit", [0, 1])
async def test_restrict_tools_per_run(monkeypatch, source, tmp_path, limit):
    source = replace(source, client=client(tmp_path, git_code_max_tool_calls=limit))
    replies = [("search_code", {"symbol": "pool_limit"})] if limit else []
    calls = provider(monkeypatch, [*replies, ("final_result", DRAFT)])
    await analyze_code(payload(source), model=agent_model(), source=source)
    assert len(calls) == limit + 1
    assert names(calls[-1]) == {"final_result"}
    assert source.calls_used == limit and not source.tools_for(payload(source))


@pytest.mark.anyio
async def test_tool_bytes_are_shared_across_new_tool_instances(source, tmp_path):
    sample = await CodeTools(source, {"pool_limit"}).search_code("pool_limit")
    size = len(json.dumps(sample, ensure_ascii=False).encode("utf-8"))
    source = replace(source, client=client(tmp_path, git_code_max_tool_bytes=size * 2 - 1))
    first = CodeTools(source, {"pool_limit"})
    second = CodeTools(source, {"pool_limit"})
    assert (await first.search_code("pool_limit"))["status"] == "available"
    used = source.bytes_used
    assert used == size
    assert await second.search_code("pool_limit") == {"status": "unavailable"}
    assert not second.matches and source.bytes_used == used and source.remaining_calls == 0


@pytest.mark.anyio
@pytest.mark.parametrize("limit,exception,requests", [
    ({"git_code_max_input_bytes": 1}, InputSizeLimitExceeded, 0),
    ({"git_code_max_http_attempts": 1}, AttemptLimitExceeded, 1),
    ({"git_code_max_output_tokens": 40}, OutputTokenLimitExceeded, 1),
])
async def test_code_caps_apply_on_top_of_investigation_limits(monkeypatch, source, tmp_path, limit, exception, requests):
    source = replace(source, client=client(tmp_path, **limit))
    calls = provider(monkeypatch, [("search_code", {"symbol": "pool_limit"})])
    trace = AnalysisTrace()
    with trace.measure(Stage.CODE), pytest.raises(exception):
        await analyze_code(payload(source), model=agent_model(), source=source)
    assert len(calls) == source.budget.attempts == requests
    assert source.budget.allocated == requests * 7


@pytest.mark.anyio
@pytest.mark.parametrize("attempts", [2, 3])
async def test_model_switch_preserves_code_and_tool_limits(monkeypatch, source, tmp_path, attempts):
    source = replace(source, client=client(tmp_path, git_code_max_tool_calls=1, git_code_max_http_attempts=attempts))
    connection = ConnectionLimits(id=uuid4())
    model = replace(agent_model("vendor/first:free"), connection=connection, free_fallback_models=("openrouter/free",))
    trace = AnalysisTrace(
        stage_models={Stage.CODE: ("openrouter", model.model_name)}, stage_connections={Stage.CODE: connection},
    )
    route = route_analyzer(partial(analyze_code, source=source), Stage.CODE, trace, model, ())
    calls = provider(monkeypatch, [("search_code", {"symbol": "pool_limit"}), ("limited", {}), ("final_result", DRAFT)])
    with trace.measure(Stage.CODE):
        if attempts == 2:
            with pytest.raises(ProviderQuotaError):
                await route(payload(source))
        else:
            assert (await route(payload(source))).summary == DRAFT["summary"]
            assert names(calls[-1]) == {"final_result"} and calls[-1]["model"] == "openrouter/free"
    assert len(calls) == source.budget.attempts == attempts
    assert [step.tool_calls for step in trace.snapshot().steps] == [1, 0]


@pytest.mark.anyio
async def test_git_and_code_share_budget_across_connections(monkeypatch, source, tmp_path):
    source = replace(source, client=client(tmp_path, enabled=False, git_code_max_http_attempts=1))
    calls = provider(monkeypatch, [("final_result", DRAFT)])
    trace = AnalysisTrace(stage_connections={
        Stage.GIT: ConnectionLimits(id=uuid4()), Stage.CODE: ConnectionLimits(id=uuid4()),
    })
    with trace.measure(Stage.GIT):
        await analyze_git(payload(source), model=agent_model(), source=source)
    with trace.measure(Stage.CODE), pytest.raises(AttemptLimitExceeded):
        await analyze_code(payload(source), model=agent_model(), source=source)
    assert len(calls) == 1
    assert source.budget.allocated == 7
    assert source.budget.input_bytes == trace.snapshot().steps[0].input_bytes > 0
