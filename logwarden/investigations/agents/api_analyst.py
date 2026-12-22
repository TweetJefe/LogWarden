import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from pydantic import ValidationError

from logwarden.evidence.api import HTTP_METHODS, group_api_errors, normalize_route
from logwarden.evidence.items import ApiEvidence
from logwarden.investigations.agents.contracts import (
    AgentInput,
    AgentResult,
    AgentStatus,
    Analyst,
    ApiAnalysisDraft,
    Finding,
)
from logwarden.investigations.agents.prompts import API_ANALYST_V1
from logwarden.investigations.agents.runtime import AGENT_TIMEOUT_SECONDS, AgentModel, run_agent
from logwarden.investigations.exceptions import ReportGenerationError, RunLimitExceeded

MAX_API_PAYLOAD_BYTES = 8192
MAX_GROUPS = 20
MAX_EXAMPLES = 3
ApiAnalyzer = Callable[[str], Awaitable[ApiAnalysisDraft]]


async def analyze_api(payload: str, *, model: AgentModel) -> ApiAnalysisDraft:
    return await run_agent(API_ANALYST_V1, payload, model=model)


def prepare_api_payload(data: AgentInput) -> tuple[str, dict[int, str]]:
    rows = (
        item for item in data.evidence
        if isinstance(item, ApiEvidence) and item.line_number is not None
        and item.status_code >= 400 and item.method in HTTP_METHODS
        and data.context.window_start <= item.timestamp <= data.context.window_end
        and normalize_route(item.route) == item.route
    )
    groups = []
    references = {}
    payload = ""
    for group in group_api_errors(rows):
        ordered = sorted(group, key=lambda row: (row.timestamp, row.line_number or 0))
        first = ordered[0]
        examples = {row.line_number: row.reference for row in ordered[:MAX_EXAMPLES] if row.line_number is not None}
        entry = {
            "method": first.method, "route": first.route, "status_code": first.status_code,
            "count": len(group), "first_seen": first.timestamp.isoformat(),
            "last_seen": ordered[-1].timestamp.isoformat(), "line_numbers": list(examples),
        }
        candidate = json.dumps({"http_errors": [*groups, entry]}, ensure_ascii=False, separators=(",", ":"))
        if len(candidate.encode("utf-8")) > MAX_API_PAYLOAD_BYTES:
            continue
        groups.append(entry)
        references.update(examples)
        payload = candidate
        if len(groups) == MAX_GROUPS:
            break
    return payload, references


@dataclass(frozen=True, slots=True)
class ApiAnalystAgent:
    analyze: ApiAnalyzer

    async def run(self, data: AgentInput) -> AgentResult:
        if data.agent != Analyst.API:
            raise ValueError("Expected input for the API analyst")
        investigation_id = data.context.investigation_id
        payload, references = prepare_api_payload(data)
        if not references:
            return AgentResult(
                investigation_id=investigation_id, agent=Analyst.API, status=AgentStatus.SKIPPED,
                summary="No HTTP errors with a method and route were found in the snapshot.",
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
                investigation_id=investigation_id, agent=Analyst.API, status=AgentStatus.FAILED,
                summary="The model returned an invalid response for API analysis.",
            )

        findings = []
        for hypothesis in draft.hypotheses:
            if any(number not in references for number in hypothesis.line_numbers):
                return AgentResult(
                    investigation_id=investigation_id, agent=Analyst.API, status=AgentStatus.FAILED,
                    summary="The model cited a line outside the HTTP error sample. API findings were rejected.",
                )
            findings.append(Finding(
                explanation=hypothesis.explanation, confidence=hypothesis.confidence,
                evidence_ids=tuple(references[n] for n in dict.fromkeys(hypothesis.line_numbers)),
            ))
        result = AgentResult(
            investigation_id=investigation_id, agent=Analyst.API, status=AgentStatus.COMPLETED,
            summary=draft.summary, findings=tuple(findings), next_steps=draft.next_steps,
        )
        result.validate_for(data)
        return result
