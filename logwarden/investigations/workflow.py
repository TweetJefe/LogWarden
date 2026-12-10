import asyncio
from collections.abc import Awaitable, Callable

from langgraph.graph import END, START, StateGraph

from logwarden.evidence.schemas import EvidenceResponse
from logwarden.investigations.agents.log_analyst import ReportGenerationError
from logwarden.investigations.report_input import prepare_lines
from logwarden.investigations.state import InvestigationState, PromptLine
from logwarden.reports.schemas import ReportDraft, ReportResponse


async def generate_report(
    snapshot: EvidenceResponse, analyze: Callable[[list[PromptLine]], Awaitable[ReportDraft]],
) -> ReportResponse:
    def prepare(state: InvestigationState):
        return {"lines": prepare_lines(snapshot)}

    async def analyze_evidence(state: InvestigationState):
        try:
            async with asyncio.timeout(60):
                return {"draft": await analyze(state["lines"])}
        except TimeoutError:
            raise ReportGenerationError("OpenRouter analysis timed out") from None

    def finalize(state: InvestigationState):
        numbers = [line["line_number"] for line in state["lines"]]
        draft = state.get("draft") or ReportDraft(
            assessment="insufficient_evidence",
            summary="В снимке нет строк, доступных для анализа после отбора.",
            hypotheses=[], next_steps=["Проверьте источник логов и время сбоя."],
        )
        for hypothesis in draft.hypotheses:
            if not set(hypothesis.line_numbers).issubset(numbers):
                raise ReportGenerationError("The model cited a line outside the supplied evidence")
        return {"report": ReportResponse(**draft.model_dump(), analyzed_line_numbers=numbers)}

    graph = StateGraph(InvestigationState)
    graph.add_node("prepare", prepare)
    graph.add_node("analyze", analyze_evidence)
    graph.add_node("finalize", finalize)
    graph.add_edge(START, "prepare")
    graph.add_conditional_edges("prepare", lambda state: "analyze" if state["lines"] else "finalize",
                                {"analyze": "analyze", "finalize": "finalize"})
    graph.add_edge("analyze", "finalize")
    graph.add_edge("finalize", END)
    result = await graph.compile().ainvoke({})
    return result["report"]
