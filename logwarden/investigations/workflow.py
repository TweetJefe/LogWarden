import asyncio
from collections.abc import Awaitable, Callable
from uuid import UUID

from langgraph.graph import END, START, StateGraph

from logwarden.evidence.items import LogEvidence
from logwarden.evidence.schemas import EvidenceResponse
from logwarden.investigations.agents.contracts import (
    AgentInput,
    AgentResult,
    AgentStatus,
    Analyst,
    Finding,
    InvestigationContext,
)
from logwarden.investigations.agents.log_analyst import ReportGenerationError
from logwarden.investigations.report_input import prepare_evidence, prompt_line
from logwarden.investigations.state import InvestigationState, PromptLine
from logwarden.reports.schemas import Hypothesis, ReportDraft, ReportResponse

LogAnalyzer = Callable[[list[PromptLine]], Awaitable[ReportDraft]]


async def run_log_analyst(data: AgentInput, analyze: LogAnalyzer) -> AgentResult:
    if data.agent != Analyst.LOG:
        raise ValueError("Expected input for the log analyst")
    lines = [prompt_line(item) for item in data.evidence if isinstance(item, LogEvidence)]
    if not lines:
        return AgentResult(
            investigation_id=data.context.investigation_id, agent=data.agent, status=AgentStatus.SKIPPED,
            summary="В снимке нет строк, доступных для анализа после отбора.",
            next_steps=("Проверьте источник логов и время сбоя.",),
        )

    try:
        async with asyncio.timeout(60):
            draft = await analyze(lines)
    except TimeoutError:
        raise ReportGenerationError("OpenRouter analysis timed out") from None

    result = AgentResult(
        investigation_id=data.context.investigation_id, agent=data.agent, status=AgentStatus.COMPLETED,
        summary=draft.summary, next_steps=tuple(draft.next_steps),
        findings=tuple(
            Finding(
                explanation=hypothesis.explanation, confidence=hypothesis.confidence,
                evidence_ids=tuple(LogEvidence.reference_for(number) for number in hypothesis.line_numbers),
            )
            for hypothesis in draft.hypotheses
        ),
    )
    try:
        result.validate_for(data)
    except ValueError as exc:
        raise ReportGenerationError("The model cited a line outside the supplied evidence") from exc
    return result


def finalize(state: InvestigationState) -> dict[str, ReportResponse]:
    result = next(item for item in state.results if item.agent == Analyst.LOG)
    numbers = {item.reference: item.line_number for item in state.evidence if isinstance(item, LogEvidence)}
    hypotheses = [
        Hypothesis(
            explanation=finding.explanation, confidence=finding.confidence,
            line_numbers=[numbers[ref] for ref in finding.evidence_ids],
        )
        for finding in result.findings
    ]
    report = ReportResponse(
        assessment="hypotheses" if hypotheses else "insufficient_evidence",
        summary=result.summary, hypotheses=hypotheses, next_steps=list(result.next_steps),
        analyzed_line_numbers=list(numbers.values()),
    )
    return {"report": report}


async def run_investigation(
    snapshot: EvidenceResponse, analyze: LogAnalyzer, *, incident_id: UUID | None = None,
) -> InvestigationState:
    initial = InvestigationState(
        context=InvestigationContext(
            investigation_id=snapshot.investigation_id, incident_id=incident_id,
            service_name=snapshot.service_name, window_start=snapshot.window_start, window_end=snapshot.window_end,
        ),
        evidence=prepare_evidence(snapshot),
    )

    async def analyze_evidence(state: InvestigationState):
        result = await run_log_analyst(state.for_agent(Analyst.LOG), analyze)
        return {"results": (result,)}

    graph = StateGraph(InvestigationState)
    graph.add_node("analyze", analyze_evidence)
    graph.add_node("finalize", finalize)
    graph.add_edge(START, "analyze")
    graph.add_edge("analyze", "finalize")
    graph.add_edge("finalize", END)
    result = await graph.compile().ainvoke(initial)
    return InvestigationState.model_validate(result)


async def generate_report(
    snapshot: EvidenceResponse, analyze: LogAnalyzer, *, incident_id: UUID | None = None,
) -> ReportResponse:
    state = await run_investigation(snapshot, analyze, incident_id=incident_id)
    if state.report is None:
        raise ReportGenerationError("Investigation finished without a report")
    return state.report
