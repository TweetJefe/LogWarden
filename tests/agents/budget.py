import json
from functools import partial

import httpx

from logwarden.evidence.items import ApiEvidence, GitEvidence
from logwarden.investigations.agents.api_analyst import analyze_api
from logwarden.investigations.agents.git_analyst import analyze_git
from logwarden.investigations.agents.investigator import analyze_root_cause
from logwarden.investigations.agents.log_analyst import analyze_logs
from logwarden.investigations.workflow import run_investigation
from tests.agents.provider import agent_model, completion
from tests.support.reports import draft, snapshot

SHA = "b" * 40


def configure_provider(monkeypatch, fail_on=()):
    calls = []

    async def send(self, request):
        body = json.loads(request.content)
        payload = json.loads(body["messages"][-1]["content"])
        if isinstance(payload, list):
            stage = "log"
            answer = draft(1).model_dump()
        elif "findings" in payload:
            stage = "investigator"
            answer = {"summary": "Check the pool", "hypotheses": [], "next_steps": ["Compare traces"]}
        else:
            stage = "git" if "commits" in payload else "api"
            ref = {"commit_shas": [SHA]} if stage == "git" else {"line_numbers": [1]}
            answer = {
                "summary": "Timeout",
                "hypotheses": [{"explanation": "Pool size", "confidence": "low", **ref}],
                "next_steps": ["Check pool size"],
            }
        calls.append(stage)
        if stage in fail_on:
            return httpx.Response(503, headers={"Retry-After": "0.001"}, json={"error": {"message": "busy"}})
        return completion(request, answer)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    return calls


async def investigate(trace, *, git=True, api=True, local_fallback=False):
    evidence = snapshot([("ERROR", "database timeout")])
    commit = GitEvidence(commit_sha=SHA, summary="Change pool size", committed_at=evidence.window_start)
    request = ApiEvidence(
        request_id="line-1", line_number=1, timestamp=evidence.window_start,
        method="GET", route="/billing", status_code=500,
    )
    model = agent_model()
    return await run_investigation(
        evidence, partial(analyze_logs, model=model), local_fallback=local_fallback,
        git_evidence=(commit,), git_analyzer=partial(analyze_git, model=model) if git else None,
        api_evidence=(request,), api_analyzer=partial(analyze_api, model=model) if api else None,
        root_cause_analyzer=partial(analyze_root_cause, model=model), trace=trace,
    )
