import json
import subprocess
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest

from logwarden.core.config import Settings
from logwarden.evidence.schemas import GitContext
from logwarden.integrations.git import GitClient
from logwarden.investigations.agents.code_tools import CodeToolSource, CodeTools
from logwarden.investigations.agents.git_analyst import analyze_git
from logwarden.investigations.exceptions import AttemptLimitExceeded
from logwarden.investigations.metrics import AnalysisTrace, Stage
from logwarden.services.schemas import DeploymentCreate
from tests.agents.provider import agent_model, responded
from tests.support.git_history import build_history

WHEN = datetime(2026, 1, 2, tzinfo=UTC)
DRAFT = {"summary": "Check the pool", "hypotheses": [], "next_steps": ["Compare traces"]}


def client(root, *, snippets=True, enabled=True):
    return GitClient(Settings(
        _env_file=None, database_url="postgresql://localhost/test", git_source_root=root,
        git_code_tools_enabled=enabled, git_context_include_code=snippets,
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
