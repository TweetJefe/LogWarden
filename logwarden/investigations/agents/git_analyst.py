import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from pydantic import ValidationError

from logwarden.evidence.code import CodeContext
from logwarden.evidence.filters import SENSITIVE
from logwarden.evidence.git_diff import DeploymentDiff
from logwarden.evidence.items import GitEvidence
from logwarden.integrations.git import MAX_COMMITS, MAX_SUBJECT_CHARS, OMITTED_SUBJECT
from logwarden.investigations.agents.code_tools import CodeToolSource
from logwarden.investigations.agents.contracts import (
    AgentInput,
    AgentResult,
    AgentStatus,
    Analyst,
    Finding,
    GitAnalysisDraft,
)
from logwarden.investigations.agents.prompts import GIT_ANALYST_V3, GIT_ANALYST_V4
from logwarden.investigations.agents.runtime import AgentModel, run_agent
from logwarden.investigations.exceptions import ReportGenerationError, RunLimitExceeded

MAX_GIT_PAYLOAD_BYTES = 8192
GitAnalyzer = Callable[[str], Awaitable[GitAnalysisDraft]]


async def analyze_git(
    payload: str, *, model: AgentModel, source: CodeToolSource | None = None,
) -> GitAnalysisDraft:
    tools = source.tools_for(payload) if source else ()
    return await run_agent(
        GIT_ANALYST_V4 if tools else GIT_ANALYST_V3, payload, model=model, tools=tools,
        code_budget=source.budget if source else None,
    )


def prepare_commits(data: AgentInput, log_summary: str) -> tuple[str, dict[str, str]]:
    context = data.context
    incident_at = context.window_start + (context.window_end - context.window_start) / 2
    commits = []
    references = {}
    payload = ""
    for item in data.evidence:
        if not isinstance(item, GitEvidence) or item.committed_at is None or item.committed_at > incident_at:
            continue
        subject = item.summary.strip()
        if not subject or subject == OMITTED_SUBJECT or SENSITIVE.search(subject):
            continue
        entry = {
            "sha": item.commit_sha, "committed_at": item.committed_at.isoformat(),
            "subject": subject[:MAX_SUBJECT_CHARS],
        }
        candidate = json.dumps(
            {"incident_at": incident_at.isoformat(), "log_summary": log_summary[:600], "commits": [*commits, entry]},
            ensure_ascii=False, separators=(",", ":"),
        )
        if len(candidate.encode("utf-8")) > MAX_GIT_PAYLOAD_BYTES:
            continue
        commits.append(entry)
        references[item.commit_sha] = item.reference
        payload = candidate
        if len(commits) == MAX_COMMITS:
            break
    return payload, references


def _encode(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _size(payload: dict) -> int:
    return len(_encode(payload).encode("utf-8"))


def _add_code(payload: dict, code: CodeContext, budget: int) -> None:
    snippets = []
    payload["code_context"] = {
        "commit_sha": code.commit_sha, "deployed_at": code.deployed_at.isoformat(), "snippets": snippets,
    }
    for location in code.locations:
        if not location.preview or SENSITIVE.search(location.path) or any(SENSITIVE.search(s) for s in location.preview):
            continue
        snippets.append({
            "file": location.path.rsplit("/", 1)[-1], "line_number": location.line_number,
            "start_line": location.start_line, "lines": location.preview,
            "changed_in_deployment": location.changed_in_deployment,
        })
        if _size(payload) > budget:
            snippets.pop()
    if not snippets:
        del payload["code_context"]


def _add_diff(payload: dict, diff: DeploymentDiff) -> None:
    changes = []
    comparison = {
        "base_sha": diff.base_sha, "target_sha": diff.target_sha,
        "base_deployed_at": diff.base_deployed_at.isoformat(), "target_deployed_at": diff.target_deployed_at.isoformat(),
        "files": changes, "truncated": diff.truncated,
    }
    payload["deployment_diff"] = comparison
    for file in diff.files:
        entry = {"file": file.path.rsplit("/", 1)[-1], "change": file.change, "hunks": []}
        if file.previous_path:
            entry["previous_file"] = file.previous_path.rsplit("/", 1)[-1]
        changes.append(entry)
        if _size(payload) > MAX_GIT_PAYLOAD_BYTES:
            changes.pop()
            comparison["truncated"] = True
            break
        for hunk in file.hunks:
            row = hunk.model_dump()
            entry["hunks"].append(row)
            if hunk.preview:
                row["sample"] = hunk.preview
                if _size(payload) > MAX_GIT_PAYLOAD_BYTES:
                    del row["sample"]
                    comparison["truncated"] = True
            if _size(payload) > MAX_GIT_PAYLOAD_BYTES:
                entry["hunks"].pop()
                comparison["truncated"] = True
                break
    if not changes:
        del payload["deployment_diff"]


def prepare_deployment(
    data: AgentInput, log_summary: str, diff: DeploymentDiff | None, code: CodeContext | None,
) -> tuple[str, dict[str, str]]:
    incident_at = data.context.window_start + (data.context.window_end - data.context.window_start) / 2
    if diff is not None:
        if not diff.base_deployed_at < diff.target_deployed_at <= incident_at:
            return "", {}
        sha = diff.target_sha
        deployed_at = diff.target_deployed_at
    elif code is not None and code.deployed_at <= incident_at:
        sha = code.commit_sha
        deployed_at = code.deployed_at
    else:
        return "", {}
    target = next((item for item in data.evidence if isinstance(item, GitEvidence) and item.commit_sha == sha), None)
    if not target:
        return "", {}
    subject = target.summary.strip()
    if not subject or SENSITIVE.search(subject) or subject == OMITTED_SUBJECT:
        subject = "Deployed revision"
    payload = {
        "incident_at": incident_at.isoformat(), "log_summary": log_summary[:600],
        "commits": [{"sha": sha, "subject": subject[:MAX_SUBJECT_CHARS]}],
    }

    has_diff = diff is not None and bool(diff.files)
    if code and code.status == "available" and code.commit_sha == sha and code.deployed_at == deployed_at:
        _add_code(payload, code, MAX_GIT_PAYLOAD_BYTES - (2048 if has_diff else 0))
    if diff and diff.files:
        _add_diff(payload, diff)
    if "code_context" not in payload and "deployment_diff" not in payload:
        return "", {}
    return _encode(payload), {sha: target.reference}


@dataclass(frozen=True, slots=True)
class GitAnalystAgent:
    analyze: GitAnalyzer
    diff: DeploymentDiff | None = None
    code_context: CodeContext | None = None

    async def run(self, data: AgentInput, *, log_summary: str | None) -> AgentResult:
        if data.agent != Analyst.GIT:
            raise ValueError("Expected input for the Git analyst")
        investigation_id = data.context.investigation_id
        if not log_summary or not log_summary.strip() or SENSITIVE.search(log_summary):
            return AgentResult(
                investigation_id=investigation_id, agent=Analyst.GIT, status=AgentStatus.SKIPPED,
                summary="No incident summary is available to compare with commits.",
            )
        diff = self.diff if self.diff and self.diff.status == "available" else None
        code = self.code_context
        if diff or (code and any(location.preview for location in code.locations)):
            payload, references = prepare_deployment(data, log_summary, diff, code)
        else:
            payload, references = prepare_commits(data, log_summary)
        if not references:
            return AgentResult(
                investigation_id=investigation_id, agent=Analyst.GIT, status=AgentStatus.SKIPPED,
                summary="The Git snapshot contains no eligible changes.",
            )

        try:
            draft = await self.analyze(payload)
        except RunLimitExceeded as exc:
            return AgentResult(
                investigation_id=investigation_id, agent=data.agent,
                status=AgentStatus.FAILED if exc.attempted else AgentStatus.SKIPPED, summary=str(exc),
                quota_limited=exc.quota_limited,
            )
        except (ReportGenerationError, TimeoutError, ValidationError):
            return AgentResult(
                investigation_id=investigation_id, agent=Analyst.GIT, status=AgentStatus.FAILED,
                summary="The model returned an invalid response for Git analysis.",
            )

        findings = []
        for hypothesis in draft.hypotheses:
            if any(sha not in references for sha in hypothesis.commit_shas):
                return AgentResult(
                    investigation_id=investigation_id, agent=Analyst.GIT, status=AgentStatus.FAILED,
                    summary="The model cited a commit outside the supplied set. Git findings were rejected.",
                )
            findings.append(Finding(
                explanation=hypothesis.explanation, confidence=hypothesis.confidence,
                evidence_ids=tuple(references[sha] for sha in dict.fromkeys(hypothesis.commit_shas)),
            ))
        result = AgentResult(
            investigation_id=investigation_id, agent=Analyst.GIT, status=AgentStatus.COMPLETED,
            summary=draft.summary, findings=tuple(findings), next_steps=draft.next_steps,
        )
        result.validate_for(data)
        return result
