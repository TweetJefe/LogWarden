import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from pydantic import ValidationError

from logwarden.evidence.filters import SENSITIVE
from logwarden.evidence.git_diff import DeploymentDiff
from logwarden.evidence.items import GitEvidence
from logwarden.integrations.git import MAX_COMMITS, MAX_SUBJECT_CHARS, OMITTED_SUBJECT
from logwarden.investigations.agents.contracts import (
    AgentInput,
    AgentResult,
    AgentStatus,
    Analyst,
    Finding,
    GitAnalysisDraft,
)
from logwarden.investigations.agents.prompts import GIT_ANALYST_V2
from logwarden.investigations.agents.runtime import AgentModel, run_agent
from logwarden.investigations.exceptions import ReportGenerationError, RunLimitExceeded

MAX_GIT_PAYLOAD_BYTES = 8192
GitAnalyzer = Callable[[str], Awaitable[GitAnalysisDraft]]


async def analyze_git(payload: str, *, model: AgentModel) -> GitAnalysisDraft:
    return await run_agent(GIT_ANALYST_V2, payload, model=model)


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


def prepare_diff(data: AgentInput, log_summary: str, diff: DeploymentDiff) -> tuple[str, dict[str, str]]:
    target = next((
        item for item in data.evidence if isinstance(item, GitEvidence) and item.commit_sha == diff.target_sha
    ), None)
    context = data.context
    incident_at = context.window_start + (context.window_end - context.window_start) / 2
    if not target or not diff.files or not diff.base_deployed_at < diff.target_deployed_at <= incident_at:
        return "", {}
    subject = target.summary.strip()
    if not subject or SENSITIVE.search(subject) or subject == OMITTED_SUBJECT:
        subject = "Deployed revision"
    changes = []
    comparison = {
        "base_sha": diff.base_sha, "target_sha": diff.target_sha,
        "base_deployed_at": diff.base_deployed_at.isoformat(), "target_deployed_at": diff.target_deployed_at.isoformat(),
        "files": changes, "truncated": diff.truncated,
    }
    payload = {
        "incident_at": incident_at.isoformat(), "log_summary": log_summary[:600],
        "commits": [{"sha": target.commit_sha, "subject": subject[:MAX_SUBJECT_CHARS]}],
        "deployment_diff": comparison,
    }

    def encode() -> str:
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

    for file in diff.files:
        entry = {"file": file.path.rsplit("/", 1)[-1], "change": file.change, "hunks": []}
        if file.previous_path:
            entry["previous_file"] = file.previous_path.rsplit("/", 1)[-1]
        changes.append(entry)
        if len(encode().encode("utf-8")) > MAX_GIT_PAYLOAD_BYTES:
            changes.pop()
            comparison["truncated"] = True
            break
        for hunk in file.hunks:
            row = hunk.model_dump()
            entry["hunks"].append(row)
            if hunk.preview:
                row["sample"] = hunk.preview
                if len(encode().encode("utf-8")) > MAX_GIT_PAYLOAD_BYTES:
                    del row["sample"]
                    comparison["truncated"] = True
            if len(encode().encode("utf-8")) > MAX_GIT_PAYLOAD_BYTES:
                entry["hunks"].pop()
                comparison["truncated"] = True
                break
    if not changes:
        return "", {}
    return encode(), {target.commit_sha: target.reference}


@dataclass(frozen=True, slots=True)
class GitAnalystAgent:
    analyze: GitAnalyzer
    diff: DeploymentDiff | None = None

    async def run(self, data: AgentInput, *, log_summary: str | None) -> AgentResult:
        if data.agent != Analyst.GIT:
            raise ValueError("Expected input for the Git analyst")
        investigation_id = data.context.investigation_id
        if not log_summary or not log_summary.strip() or SENSITIVE.search(log_summary):
            return AgentResult(
                investigation_id=investigation_id, agent=Analyst.GIT, status=AgentStatus.SKIPPED,
                summary="No incident summary is available to compare with commits.",
            )
        if self.diff is not None and self.diff.status == "available":
            payload, references = prepare_diff(data, log_summary, self.diff)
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
