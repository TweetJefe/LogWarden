from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from logwarden.evidence.items import CommitSha, EvidenceSet
from logwarden.reports.schemas import LineNumber, ReportText


class Analyst(StrEnum):
    LOG = "log"
    GIT = "git"
    API = "api"
    CODE = "code"


class AgentStatus(StrEnum):
    COMPLETED = "completed"
    SKIPPED = "skipped"
    FAILED = "failed"


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class InvestigationContext(Contract):
    investigation_id: UUID
    incident_id: UUID | None = None
    service_name: str = Field(min_length=1, max_length=100)
    window_start: AwareDatetime
    window_end: AwareDatetime

    @model_validator(mode="after")
    def check_window(self) -> Self:
        if self.window_end < self.window_start:
            raise ValueError("Invalid investigation window")
        return self


class AgentInput(Contract):
    context: InvestigationContext
    agent: Analyst
    evidence: EvidenceSet

    @model_validator(mode="after")
    def check_evidence(self) -> Self:
        if any(item.source != self.agent for item in self.evidence):
            raise ValueError("Evidence does not belong to this analyst")
        return self


class Finding(Contract):
    explanation: ReportText
    confidence: Literal["low", "medium", "high"]
    evidence_ids: tuple[Annotated[str, Field(min_length=1, max_length=132)], ...] = Field(min_length=1, max_length=20)


class GitHypothesis(Contract):
    explanation: ReportText
    confidence: Literal["low", "medium"]
    commit_shas: tuple[CommitSha, ...] = Field(min_length=1, max_length=20)


class GitAnalysisDraft(Contract):
    summary: ReportText
    hypotheses: tuple[GitHypothesis, ...] = Field(max_length=3)
    next_steps: tuple[ReportText, ...] = Field(min_length=1, max_length=3)


MAX_CODE_HYPOTHESES = 3
MAX_CODE_CITATIONS = 3


class CodeCitation(Contract):
    snippet_id: int = Field(strict=True, gt=0)
    line_number: LineNumber


class CodeHypothesis(Contract):
    explanation: ReportText
    confidence: Literal["low", "medium"]
    citations: tuple[CodeCitation, ...] = Field(min_length=1, max_length=MAX_CODE_CITATIONS)


class CodeAnalysisDraft(Contract):
    summary: ReportText
    hypotheses: tuple[CodeHypothesis, ...] = Field(max_length=MAX_CODE_HYPOTHESES)
    next_steps: tuple[ReportText, ...] = Field(min_length=1, max_length=3)


class ApiHypothesis(Contract):
    explanation: ReportText
    confidence: Literal["low", "medium"]
    line_numbers: tuple[LineNumber, ...] = Field(min_length=1, max_length=20)


class ApiAnalysisDraft(Contract):
    summary: ReportText
    hypotheses: tuple[ApiHypothesis, ...] = Field(max_length=3)
    next_steps: tuple[ReportText, ...] = Field(min_length=1, max_length=3)


class AgentResult(Contract):
    investigation_id: UUID
    agent: Analyst
    status: AgentStatus
    quota_limited: bool = Field(default=False, exclude=True)
    summary: ReportText
    findings: tuple[Finding, ...] = Field(default=(), max_length=3)
    next_steps: tuple[ReportText, ...] = Field(default=(), max_length=3)

    @model_validator(mode="after")
    def check_status(self) -> Self:
        if self.status != AgentStatus.COMPLETED and self.findings:
            raise ValueError("Only completed analyses can contain findings")
        return self

    def validate_for(self, data: AgentInput) -> None:
        if self.investigation_id != data.context.investigation_id or self.agent != data.agent:
            raise ValueError("Result does not belong to this investigation and analyst")
        available = {item.reference for item in data.evidence}
        if any(not available.issuperset(finding.evidence_ids) for finding in self.findings):
            raise ValueError("Finding refers to evidence outside the analyst input")


class RootCauseHypothesis(Contract):
    explanation: ReportText
    confidence: Literal["low", "medium"]
    finding_ids: tuple[Annotated[str, Field(min_length=1, max_length=16)], ...] = Field(min_length=2, max_length=9)


class RootCauseDraft(Contract):
    summary: ReportText
    hypotheses: tuple[RootCauseHypothesis, ...] = Field(max_length=3)
    next_steps: tuple[ReportText, ...] = Field(min_length=1, max_length=3)


class RootCauseFinding(Contract):
    explanation: ReportText
    confidence: Literal["low", "medium"]
    evidence_ids: tuple[Annotated[str, Field(min_length=1, max_length=132)], ...] = Field(min_length=2, max_length=180)


class RootCauseAnalysis(Contract):
    investigation_id: UUID
    status: AgentStatus
    summary: ReportText
    findings: tuple[RootCauseFinding, ...] = Field(default=(), max_length=3)
    next_steps: tuple[ReportText, ...] = Field(default=(), max_length=3)

    @model_validator(mode="after")
    def check_status(self) -> Self:
        if self.status != AgentStatus.COMPLETED and self.findings:
            raise ValueError("Only completed analyses can contain findings")
        return self

    def validate_for(self, context: InvestigationContext, results: tuple[AgentResult, ...]) -> None:
        if self.investigation_id != context.investigation_id:
            raise ValueError("Root cause analysis belongs to another investigation")
        sources = {
            ref: result.agent for result in results if result.status == AgentStatus.COMPLETED
            for finding in result.findings for ref in finding.evidence_ids
        }
        for finding in self.findings:
            if not sources.keys() >= set(finding.evidence_ids):
                raise ValueError("Root cause analysis refers to evidence outside analyst findings")
            if len({sources[ref] for ref in finding.evidence_ids}) < 2:
                raise ValueError("A root cause hypothesis requires findings from multiple analysts")
