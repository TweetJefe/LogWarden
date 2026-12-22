from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from logwarden.investigations.agents.contracts import AgentStatus, Analyst, Contract, InvestigationContext
from logwarden.reports.schemas import ReportText


class ReportFinding(Contract):
    explanation: ReportText
    confidence: Literal["low", "medium", "high"]
    evidence_ids: tuple[Annotated[str, Field(min_length=1, max_length=132)], ...] = Field(min_length=1, max_length=180)


class ReportSection(Contract):
    source: Analyst | Literal["investigator"]
    status: AgentStatus
    summary: ReportText
    findings: tuple[ReportFinding, ...] = Field(max_length=3)

    @model_validator(mode="after")
    def check_findings(self) -> Self:
        if self.status != AgentStatus.COMPLETED and self.findings:
            raise ValueError("Unavailable sources cannot contribute hypotheses")
        return self


class Report(Contract):
    context: InvestigationContext
    assessment: Literal["hypotheses", "insufficient_evidence"]
    sections: tuple[ReportSection, ...] = Field(min_length=1, max_length=4)
    next_steps: tuple[ReportText, ...] = Field(max_length=12)

    @model_validator(mode="after")
    def check_sections(self) -> Self:
        sources = {section.source for section in self.sections}
        if Analyst.LOG not in sources or len(sources) != len(self.sections):
            raise ValueError("The report requires a log section and unique sources")
        if any(section.findings for section in self.sections) != (self.assessment == "hypotheses"):
            raise ValueError("Report assessment does not match the available findings")
        return self
