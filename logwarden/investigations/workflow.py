import logging
from collections.abc import Awaitable
from uuid import UUID

from langgraph.graph import END, START, StateGraph

from logwarden.evidence.code import CodeContext
from logwarden.evidence.git_diff import DeploymentDiff
from logwarden.evidence.items import ApiEvidence, GitEvidence, LogEvidence
from logwarden.evidence.schemas import EvidenceResponse
from logwarden.investigations.agents.api_analyst import ApiAnalystAgent, ApiAnalyzer
from logwarden.investigations.agents.code_analyst import CodeAnalystAgent, CodeAnalyzer, code_evidence
from logwarden.investigations.agents.contracts import (
    AgentInput,
    AgentResult,
    AgentStatus,
    Analyst,
    InvestigationContext,
    RootCauseAnalysis,
)
from logwarden.investigations.agents.git_analyst import GitAnalystAgent, GitAnalyzer
from logwarden.investigations.agents.investigator import InvestigatorAgent, RootCauseAnalyzer
from logwarden.investigations.agents.log_analyst import LogAnalystAgent, LogAnalyzer
from logwarden.investigations.code_validation import verified_context
from logwarden.investigations.exceptions import CostLimitExceeded, ProviderQuotaError
from logwarden.investigations.fallback import fallback_reason, local_analysis
from logwarden.investigations.metrics import AnalysisTrace, Stage
from logwarden.investigations.report_input import prepare_evidence
from logwarden.investigations.state import InvestigationState
from logwarden.reports.agent import ReportWriterAgent
from logwarden.reports.models import Report
from logwarden.reports.schemas import Hypothesis, ReportResponse


logger = logging.getLogger(__name__)


async def _run_optional(data: AgentInput, analysis: Awaitable[AgentResult]) -> AgentResult:
    try:
        result = await analysis
        result.validate_for(data)
    except Exception as exc:
        logger.warning(
            "Optional analyst %s failed for investigation %s (%s)",
            data.agent.value, data.context.investigation_id, type(exc).__name__,
        )
        result = AgentResult(
            investigation_id=data.context.investigation_id, agent=data.agent,
            status=AgentStatus.FAILED, summary="Could not complete the additional analysis.",
        )
    return result


def finalize(state: InvestigationState) -> dict[str, ReportResponse | Report]:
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
    return {
        "report": report,
        "final_report": ReportWriterAgent.run(state.context, state.results, state.root_cause_analysis),
    }


async def run_investigation(
    snapshot: EvidenceResponse, analyze: LogAnalyzer, *, incident_id: UUID | None = None,
    git_evidence: tuple[GitEvidence, ...] = (),
    git_analyzer: GitAnalyzer | None = None,
    git_diff: DeploymentDiff | None = None,
    code_context: CodeContext | None = None,
    code_analyzer: CodeAnalyzer | None = None,
    api_evidence: tuple[ApiEvidence, ...] = (),
    api_analyzer: ApiAnalyzer | None = None,
    root_cause_analyzer: RootCauseAnalyzer | None = None,
    trace: AnalysisTrace | None = None,
    local_fallback: bool = False,
) -> InvestigationState:
    trace = trace or AnalysisTrace()
    code_context = verified_context(snapshot, code_context)
    code_rows = code_evidence(code_context) if code_analyzer is not None else ()
    initial = InvestigationState(
        context=InvestigationContext(
            investigation_id=snapshot.investigation_id, incident_id=incident_id,
            service_name=snapshot.service_name, window_start=snapshot.window_start, window_end=snapshot.window_end,
        ),
        evidence=(*prepare_evidence(snapshot), *git_evidence, *api_evidence, *code_rows),
    )

    log_analyst = LogAnalystAgent(analyze)

    async def analyze_evidence(state: InvestigationState):
        data = state.for_agent(Analyst.LOG)
        try:
            with trace.measure(Stage.LOG) as step:
                result = await log_analyst.run(data)
                step.status = result.status
        except (CostLimitExceeded, ProviderQuotaError) as exc:
            if not local_fallback or not trace.uses_openrouter(Stage.LOG):
                raise
            reason = fallback_reason(exc)
            return {"results": (local_analysis(data, reason),), "fallback_reason": reason}
        return {"results": (result,)}

    def write_report(state: InvestigationState):
        with trace.measure(Stage.REPORT) as step:
            report = finalize(state)
            step.status = AgentStatus.COMPLETED
            return report

    graph = StateGraph(InvestigationState)
    graph.add_node("log_analyst", analyze_evidence)
    graph.add_node("finalize", write_report)
    graph.add_edge(START, "log_analyst")
    branches: list[str] = []

    if git_analyzer is not None:
        git_analyst = GitAnalystAgent(git_analyzer, git_diff, code_context if code_analyzer is None else None)

        async def analyze_commits(state: InvestigationState):
            with trace.measure(Stage.GIT) as step:
                logs = next(item for item in state.results if item.agent == Analyst.LOG)
                data = state.for_agent(Analyst.GIT)
                summary = logs.summary if logs.status == AgentStatus.COMPLETED else None
                result = await _run_optional(data, git_analyst.run(data, log_summary=summary))
                step.status = result.status
                return {"results": (result,)}

        graph.add_node("git_analyst", analyze_commits)
        branches.append("git_analyst")

    if code_analyzer is not None:
        code_analyst = CodeAnalystAgent(code_analyzer, code_context)

        async def analyze_source(state: InvestigationState):
            with trace.measure(Stage.CODE) as step:
                logs = next(item for item in state.results if item.agent == Analyst.LOG)
                data = state.for_agent(Analyst.CODE)
                summary = logs.summary if logs.status == AgentStatus.COMPLETED else None
                result = await _run_optional(data, code_analyst.run(data, log_summary=summary))
                step.status = result.status
                return {"results": (result,)}

        graph.add_node("code_analyst", analyze_source)
        branches.append("code_analyst")

    if api_analyzer is not None:
        api_analyst = ApiAnalystAgent(api_analyzer)

        async def analyze_endpoints(state: InvestigationState):
            with trace.measure(Stage.API) as step:
                data = state.for_agent(Analyst.API)
                result = await _run_optional(data, api_analyst.run(data))
                step.status = result.status
                return {"results": (result,)}

        graph.add_node("api_analyst", analyze_endpoints)
        branches.append("api_analyst")

    next_stage = "investigator" if root_cause_analyzer is not None else "finalize"

    def after_logs(state: InvestigationState) -> list[str]:
        if state.fallback_reason is not None:
            return ["finalize"]
        return branches or [next_stage]

    if root_cause_analyzer is not None:
        investigator = InvestigatorAgent(root_cause_analyzer)

        async def synthesize(state: InvestigationState):
            with trace.measure(Stage.INVESTIGATOR) as step:
                if local_fallback and any(
                    result.quota_limited and trace.shares_openrouter_quota(Stage(result.agent.value), Stage.INVESTIGATOR)
                    for result in state.results
                ):
                    analysis = RootCauseAnalysis(
                        investigation_id=state.context.investigation_id, status=AgentStatus.SKIPPED,
                        summary="Comparison skipped because a limit was reached. Available findings were preserved.",
                    )
                else:
                    analysis = await investigator.run(state)
                step.status = analysis.status
                return {"root_cause_analysis": analysis}

        graph.add_node("investigator", synthesize)
        graph.add_edge("investigator", "finalize")
    graph.add_conditional_edges("log_analyst", after_logs)
    if branches:
        graph.add_edge(branches, next_stage)
    graph.add_edge("finalize", END)
    result = await graph.compile().ainvoke(initial)
    return InvestigationState.model_validate(result)


async def generate_report(
    snapshot: EvidenceResponse, analyze: LogAnalyzer, *, incident_id: UUID | None = None,
    git_evidence: tuple[GitEvidence, ...] = (),
) -> ReportResponse:
    state = await run_investigation(snapshot, analyze, incident_id=incident_id, git_evidence=git_evidence)
    return state.require_report()
