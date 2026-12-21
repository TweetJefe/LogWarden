import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from pydantic import SecretStr, ValidationError

from logwarden.evidence.filters import SENSITIVE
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
from logwarden.investigations.agents.prompts import GIT_ANALYST_V1
from logwarden.investigations.agents.runtime import AGENT_TIMEOUT_SECONDS, run_agent
from logwarden.investigations.exceptions import ReportGenerationError, RunLimitExceeded

MAX_GIT_PAYLOAD_BYTES = 8192
GitAnalyzer = Callable[[str], Awaitable[GitAnalysisDraft]]


async def analyze_git(payload: str, model_name: str, api_key: SecretStr | None) -> GitAnalysisDraft:
    return await run_agent(GIT_ANALYST_V1, payload, model_name=model_name, api_key=api_key)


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


@dataclass(frozen=True, slots=True)
class GitAnalystAgent:
    analyze: GitAnalyzer

    async def run(self, data: AgentInput, *, log_summary: str | None) -> AgentResult:
        if data.agent != Analyst.GIT:
            raise ValueError("Expected input for the Git analyst")
        investigation_id = data.context.investigation_id
        if not log_summary or not log_summary.strip() or SENSITIVE.search(log_summary):
            return AgentResult(
                investigation_id=investigation_id, agent=Analyst.GIT, status=AgentStatus.SKIPPED,
                summary="Нет подходящего резюме сбоя для сопоставления с коммитами.",
            )
        payload, references = prepare_commits(data, log_summary)
        if not references:
            return AgentResult(
                investigation_id=investigation_id, agent=Analyst.GIT, status=AgentStatus.SKIPPED,
                summary="В снимке Git нет подходящих коммитов для анализа.",
            )

        try:
            async with asyncio.timeout(AGENT_TIMEOUT_SECONDS):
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
                summary="Не удалось получить корректный ответ модели для анализа Git.",
            )

        findings = []
        for hypothesis in draft.hypotheses:
            if any(sha not in references for sha in hypothesis.commit_shas):
                return AgentResult(
                    investigation_id=investigation_id, agent=Analyst.GIT, status=AgentStatus.FAILED,
                    summary="Модель сослалась на коммит вне переданной выборки. Выводы Git отклонены.",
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
