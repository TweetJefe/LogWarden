import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from pydantic import SecretStr

from logwarden.evidence.filters import SENSITIVE
from logwarden.evidence.items import LogEvidence
from logwarden.investigations.agents.contracts import AgentInput, AgentResult, AgentStatus, Analyst, Finding
from logwarden.investigations.agents.prompts import LOG_ANALYST_V2
from logwarden.investigations.agents.runtime import AGENT_TIMEOUT_SECONDS, run_agent
from logwarden.investigations.exceptions import ReportGenerationError
from logwarden.investigations.report_input import MAX_LINES, MAX_PAYLOAD_BYTES, encode_lines, prompt_line
from logwarden.investigations.state import PromptLine
from logwarden.reports.schemas import ReportDraft

LogAnalyzer = Callable[[list[PromptLine]], Awaitable[ReportDraft]]


async def analyze_logs(lines: list[PromptLine], model_name: str, api_key: SecretStr | None) -> ReportDraft:
    return await run_agent(LOG_ANALYST_V2, encode_lines(lines), model_name=model_name, api_key=api_key)


@dataclass(frozen=True, slots=True)
class LogAnalystAgent:
    analyze: LogAnalyzer

    async def run(self, data: AgentInput) -> AgentResult:
        if data.agent != Analyst.LOG:
            raise ValueError("Expected input for the log analyst")
        investigation_id = data.context.investigation_id
        if not data.evidence:
            return AgentResult(
                investigation_id=investigation_id, agent=Analyst.LOG, status=AgentStatus.SKIPPED,
                summary="В снимке нет строк, доступных для анализа после отбора.",
                next_steps=("Проверьте источник логов и время сбоя.",),
            )

        rows = [item for item in data.evidence if isinstance(item, LogEvidence)]
        lines = [prompt_line(item) for item in rows]
        if len(lines) > MAX_LINES or len(encode_lines(lines).encode("utf-8")) > MAX_PAYLOAD_BYTES:
            raise ReportGenerationError("Log evidence exceeds the analysis budget")
        if any(SENSITIVE.search(line["message"]) for line in lines):
            raise ReportGenerationError("Log evidence contains a filtered message")

        try:
            async with asyncio.timeout(AGENT_TIMEOUT_SECONDS):
                draft = await self.analyze(lines)
        except TimeoutError:
            raise ReportGenerationError("OpenRouter analysis timed out") from None

        references = {row.line_number: row.reference for row in rows}
        findings = []
        for hypothesis in draft.hypotheses:
            try:
                citations = tuple(references[n] for n in dict.fromkeys(hypothesis.line_numbers))
            except KeyError:
                raise ReportGenerationError("The model cited a line outside the supplied evidence") from None
            findings.append(Finding(
                explanation=hypothesis.explanation, confidence=hypothesis.confidence, evidence_ids=citations,
            ))

        result = AgentResult(
            investigation_id=investigation_id, agent=Analyst.LOG, status=AgentStatus.COMPLETED,
            summary=draft.summary, findings=tuple(findings), next_steps=tuple(draft.next_steps),
        )
        result.validate_for(data)
        return result
