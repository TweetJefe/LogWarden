from uuid import UUID

from langgraph.graph import END, START, StateGraph

from logwarden.evidence.items import ApiEvidence, GitEvidence, LogEvidence
from logwarden.evidence.schemas import EvidenceResponse
from logwarden.investigations.agents.api_analyst import ApiAnalystAgent, ApiAnalyzer
from logwarden.investigations.agents.contracts import AgentStatus, Analyst, InvestigationContext
from logwarden.investigations.agents.git_analyst import GitAnalystAgent, GitAnalyzer
from logwarden.investigations.agents.log_analyst import LogAnalystAgent, LogAnalyzer
from logwarden.investigations.report_input import prepare_evidence
from logwarden.investigations.state import InvestigationState
from logwarden.reports.schemas import Hypothesis, ReportResponse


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
    git_evidence: tuple[GitEvidence, ...] = (),
    git_analyzer: GitAnalyzer | None = None,
    api_evidence: tuple[ApiEvidence, ...] = (),
    api_analyzer: ApiAnalyzer | None = None,
) -> InvestigationState:
    initial = InvestigationState(
        context=InvestigationContext(
            investigation_id=snapshot.investigation_id, incident_id=incident_id,
            service_name=snapshot.service_name, window_start=snapshot.window_start, window_end=snapshot.window_end,
        ),
        evidence=(*prepare_evidence(snapshot), *git_evidence, *api_evidence),
    )

    log_analyst = LogAnalystAgent(analyze)

    async def analyze_evidence(state: InvestigationState):
        result = await log_analyst.run(state.for_agent(Analyst.LOG))
        return {"results": (result,)}

    graph = StateGraph(InvestigationState)
    graph.add_node("log_analyst", analyze_evidence)
    graph.add_node("finalize", finalize)
    graph.add_edge(START, "log_analyst")
    previous = "log_analyst"
    if git_analyzer is not None:
        git_analyst = GitAnalystAgent(git_analyzer)

        async def analyze_commits(state: InvestigationState):
            logs = next(item for item in state.results if item.agent == Analyst.LOG)
            result = await git_analyst.run(
                state.for_agent(Analyst.GIT),
                log_summary=logs.summary if logs.status == AgentStatus.COMPLETED else None,
            )
            return {"results": (result,)}

        graph.add_node("git_analyst", analyze_commits)
        graph.add_edge(previous, "git_analyst")
        previous = "git_analyst"

    if api_analyzer is not None:
        api_analyst = ApiAnalystAgent(api_analyzer)

        async def analyze_endpoints(state: InvestigationState):
            result = await api_analyst.run(state.for_agent(Analyst.API))
            return {"results": (result,)}

        graph.add_node("api_analyst", analyze_endpoints)
        graph.add_edge(previous, "api_analyst")
        previous = "api_analyst"

    graph.add_edge(previous, "finalize")
    graph.add_edge("finalize", END)
    result = await graph.compile().ainvoke(initial)
    return InvestigationState.model_validate(result)


async def generate_report(
    snapshot: EvidenceResponse, analyze: LogAnalyzer, *, incident_id: UUID | None = None,
    git_evidence: tuple[GitEvidence, ...] = (),
) -> ReportResponse:
    state = await run_investigation(snapshot, analyze, incident_id=incident_id, git_evidence=git_evidence)
    return state.require_report()
