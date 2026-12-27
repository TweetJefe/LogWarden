import json
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass

from pydantic import ValidationError

from logwarden.evidence.code import CONTEXT_RADIUS, MAX_LOCATIONS, CodeContext, CodeLocation, source_window
from logwarden.evidence.filters import SENSITIVE
from logwarden.evidence.git_diff import source_path
from logwarden.evidence.items import CodeEvidence
from logwarden.investigations.agents.code_tools import CodeToolSource
from logwarden.investigations.agents.contracts import (
    AgentInput,
    AgentResult,
    AgentStatus,
    Analyst,
    CodeAnalysisDraft,
    Finding,
)
from logwarden.investigations.agents.prompts import CODE_ANALYST_V1
from logwarden.investigations.agents.runtime import AgentModel, run_agent
from logwarden.investigations.exceptions import ReportGenerationError, RunLimitExceeded

MAX_CODE_PAYLOAD_BYTES = 8192
CodeAnalyzer = Callable[[str], Awaitable[CodeAnalysisDraft]]


async def analyze_code(payload: str, *, model: AgentModel, source: CodeToolSource) -> CodeAnalysisDraft:
    if not source.allows_context(json.loads(payload).get("code_context")):
        raise ReportGenerationError("Source access is disabled or the deployment does not match.")
    return await run_agent(
        CODE_ANALYST_V1, payload, model=model, tools=source.tools_for(payload), code_budget=source.budget,
    )


def _snippets(code: CodeContext) -> Iterator[tuple[int, CodeLocation, tuple[CodeEvidence, ...]]]:
    if code.status != "available":
        return
    for index, location in enumerate(code.locations[:MAX_LOCATIONS], 1):
        lines = location.preview
        if (
            not lines or not location.log_line_numbers or not source_path(location.path.encode("utf-8"))
            or not 1 <= location.start_line <= location.line_number <= location.end_line
            or location.line_number - location.start_line > CONTEXT_RADIUS
            or location.end_line - location.line_number > CONTEXT_RADIUS
            or len(lines) != location.end_line - location.start_line + 1
            or source_window(list(lines), 1, len(lines)) != lines
        ):
            continue
        rows = tuple(
            CodeEvidence(commit_sha=code.commit_sha, path=location.path, snippet_id=index, line_number=number)
            for number, line in enumerate(lines, location.start_line) if line.strip()
        )
        if rows:
            yield index, location, rows


def code_evidence(code: CodeContext | None) -> tuple[CodeEvidence, ...]:
    if code is None:
        return ()
    return tuple(row for _, _, rows in _snippets(code) for row in rows)


def prepare_code_payload(
    data: AgentInput, code: CodeContext | None, log_summary: str | None,
) -> tuple[str, dict[tuple[int, int], str]]:
    incident_at = data.context.window_start + (data.context.window_end - data.context.window_start) / 2
    if not code or code.deployed_at > incident_at:
        return "", {}
    if not log_summary or not log_summary.strip() or SENSITIVE.search(log_summary):
        return "", {}
    allowed = set(data.evidence)
    snippets = []
    body = {
        "log_summary": log_summary.strip()[:600],
        "code_context": {
            "commit_sha": code.commit_sha, "deployed_at": code.deployed_at.isoformat(), "snippets": snippets,
        },
    }
    payload = ""
    references = {}
    for index, location, rows in _snippets(code):
        if not allowed.issuperset(rows):
            continue
        snippets.append({
            "snippet_id": index, "file": location.path.rsplit("/", 1)[-1],
            "line_number": location.line_number, "start_line": location.start_line,
            "changed_in_deployment": location.changed_in_deployment, "lines": location.preview,
        })
        candidate = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        if len(candidate.encode("utf-8")) > MAX_CODE_PAYLOAD_BYTES:
            snippets.pop()
            continue
        payload = candidate
        references.update({(index, row.line_number): row.reference for row in rows})
    return payload, references


@dataclass(frozen=True, slots=True)
class CodeAnalystAgent:
    analyze: CodeAnalyzer
    code_context: CodeContext | None

    async def run(self, data: AgentInput, *, log_summary: str | None) -> AgentResult:
        if data.agent != Analyst.CODE:
            raise ValueError("Expected input for the code analyst")
        investigation_id = data.context.investigation_id
        payload, references = prepare_code_payload(data, self.code_context, log_summary)
        if not references:
            return AgentResult(
                investigation_id=investigation_id, agent=data.agent, status=AgentStatus.SKIPPED,
                summary="No eligible deployed source and incident summary are available for code analysis.",
            )

        try:
            draft = await self.analyze(payload)
            prose = (draft.summary, *draft.next_steps, *(item.explanation for item in draft.hypotheses))
            if any(SENSITIVE.search(text) for text in prose):
                raise ReportGenerationError("Sensitive content in code analysis.")
            findings = []
            for item in draft.hypotheses:
                ids = dict.fromkeys(references[c.snippet_id, c.line_number] for c in item.citations)
                findings.append(Finding(
                    explanation=item.explanation, confidence=item.confidence, evidence_ids=tuple(ids),
                ))
        except RunLimitExceeded as exc:
            return AgentResult(
                investigation_id=investigation_id, agent=data.agent,
                status=AgentStatus.FAILED if exc.attempted else AgentStatus.SKIPPED,
                summary=str(exc), quota_limited=exc.quota_limited,
            )
        except (KeyError, ReportGenerationError, TimeoutError, ValidationError):
            return AgentResult(
                investigation_id=investigation_id, agent=data.agent, status=AgentStatus.FAILED,
                summary="Code analysis failed or its source citations could not be verified.",
            )

        result = AgentResult(
            investigation_id=investigation_id, agent=data.agent, status=AgentStatus.COMPLETED,
            summary=draft.summary, findings=tuple(findings), next_steps=draft.next_steps,
        )
        result.validate_for(data)
        return result
