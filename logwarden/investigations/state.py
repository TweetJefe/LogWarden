from typing import Annotated, NotRequired, Self

from pydantic import BaseModel, ConfigDict, model_validator
from typing_extensions import TypedDict

from logwarden.evidence.items import CodeEvidence, EvidenceSet, LogEvidence
from logwarden.investigations.agents.contracts import (
    AgentInput,
    AgentResult,
    Analyst,
    InvestigationContext,
    RootCauseAnalysis,
)
from logwarden.investigations.exceptions import ReportGenerationError
from logwarden.investigations.investigation_status import FallbackReason
from logwarden.reports.agent import ReportWriterAgent
from logwarden.reports.models import Report
from logwarden.reports.schemas import ReportResponse


class PromptLine(TypedDict):
    line_number: int
    timestamp: str
    level: str
    status_code: NotRequired[int]
    message: str


def merge_results(left: tuple[AgentResult, ...], right: tuple[AgentResult, ...]) -> tuple[AgentResult, ...]:
    results: dict[Analyst, AgentResult] = {}
    for item in (*left, *right):
        if item.agent in results and results[item.agent] != item:
            raise ValueError(f"Conflicting results for {item.agent}")
        results[item.agent] = item
    return tuple(results[key] for key in sorted(results))


class InvestigationState(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    context: InvestigationContext
    evidence: EvidenceSet
    results: Annotated[tuple[AgentResult, ...], merge_results] = ()
    fallback_reason: FallbackReason | None = None
    report: ReportResponse | None = None
    final_report: Report | None = None
    root_cause_analysis: RootCauseAnalysis | None = None

    def cited_code(self) -> tuple[CodeEvidence, ...]:
        cited = {
            ref for result in self.results if result.agent == Analyst.CODE
            for finding in result.findings for ref in finding.evidence_ids
        }
        return tuple(item for item in self.evidence if isinstance(item, CodeEvidence) and item.reference in cited)

    def require_report(self) -> ReportResponse:
        if self.report is None:
            raise ReportGenerationError("Investigation finished without a report")
        return self.report

    def for_agent(self, agent: Analyst) -> AgentInput:
        return AgentInput(
            context=self.context, agent=agent,
            evidence=tuple(item for item in self.evidence if item.source == agent),
        )

    @model_validator(mode="after")
    def validate_results(self) -> Self:
        if len({result.agent for result in self.results}) != len(self.results):
            raise ValueError("Duplicate analyst result")
        for result in self.results:
            result.validate_for(self.for_agent(result.agent))
        if self.root_cause_analysis is not None:
            self.root_cause_analysis.validate_for(self.context, self.results)
        if self.report is not None:
            available = {item.line_number for item in self.evidence if isinstance(item, LogEvidence)}
            analyzed = set(self.report.analyzed_line_numbers)
            if not analyzed <= available or any(
                not analyzed.issuperset(hypothesis.line_numbers) for hypothesis in self.report.hypotheses
            ):
                raise ValueError("Report refers to a line outside the analyzed evidence")
        if self.final_report is not None:
            expected = ReportWriterAgent.run(self.context, self.results, self.root_cause_analysis)
            if self.final_report != expected:
                raise ValueError("Final report does not match the validated investigation results")
        return self
