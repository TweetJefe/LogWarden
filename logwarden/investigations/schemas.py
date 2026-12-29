from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictBool, model_validator

from logwarden.evidence.code import CodeContext
from logwarden.evidence.code_search import CodeSearchResult
from logwarden.evidence.git_diff import DeploymentDiff
from logwarden.evidence.items import ApiEvidence, CodeEvidence, CommitSha
from logwarden.evidence.schemas import GitSnapshot
from logwarden.evidence.stack_trace import StackTrace
from logwarden.investigations.agents.contracts import (
    MAX_CODE_CITATIONS, MAX_CODE_HYPOTHESES, AgentResult, RootCauseAnalysis,
)
from logwarden.investigations.code_validation import valid_report_sources
from logwarden.investigations.investigation_status import FallbackReason, InvestigationSource, InvestigationStatus
from logwarden.investigations.metrics import AnalysisMetrics, GenerationAttempt
from logwarden.reports.models import Report
from logwarden.reports.schemas import ReportResponse


AgentProfileIds = dict[Literal["log", "git", "api", "code", "investigator"], UUID]


def unique_profiles(ids: list[UUID]) -> list[UUID]:
    if len(set(ids)) != len(ids):
        raise ValueError("Fallback profiles must be distinct")
    return ids


FallbackProfileIds = Annotated[list[UUID], Field(max_length=3), AfterValidator(unique_profiles)]


class InvestigationCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    incident_id: UUID
    local_only: StrictBool = Field(default=False, description="Restrict this investigation to local model endpoints.")
    agent_profile_ids: AgentProfileIds = Field(default_factory=dict)
    fallback_profile_ids: FallbackProfileIds = Field(default_factory=list)
    model_profile_id: UUID | None = None
    model_provider: str | None = Field(default=None, min_length=1)
    model_name: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def select_model(self) -> "InvestigationCreate":
        if self.model_profile_id is not None:
            if self.model_provider is not None or self.model_name is not None:
                raise ValueError("A model profile cannot be combined with manual model settings")
        elif self.model_provider is None or self.model_name is None:
            raise ValueError("Provide model_profile_id or both model_provider and model_name")
        return self


class InvestigationUpdate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    model_provider: str | None = Field(default=None, min_length=1)
    model_name: str | None = Field(default=None, min_length=1)
    model_profile_id: UUID | None = None
    local_only: StrictBool | None = Field(default=None, description="Enable local-only mode before queuing.")
    fallback_profile_ids: FallbackProfileIds | None = Field(
        default=None, description="Ordered fallback profiles for all agents. An empty list disables fallback.",
    )
    agent_profile_ids: AgentProfileIds | None = Field(
        default=None, description="Replace all per-agent assignments. An empty object clears all overrides.",
    )

    @model_validator(mode="after")
    def reject_explicit_nulls(self) -> "InvestigationUpdate":
        if self.model_profile_id is not None and (self.model_provider is not None or self.model_name is not None):
            raise ValueError("A model profile cannot be combined with manual model settings")
        for field_name in self.model_fields_set:
            if getattr(self, field_name) is None:
                raise ValueError(f"Field '{field_name}' cannot be null")
        return self


class InvestigationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    incident_id: UUID
    status: InvestigationStatus
    local_only: bool = False
    source: InvestigationSource = InvestigationSource.MANUAL
    triggered_at: datetime | None = None
    created_at: datetime
    queued_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None
    model_profile_id: UUID | None = None
    agent_profile_ids: AgentProfileIds = Field(default_factory=dict)
    fallback_profile_ids: FallbackProfileIds = Field(default_factory=list)
    model_provider: str
    model_name: str
    error_message: str | None


class InvestigationErrorLine(BaseModel):
    line_number: int
    level: Literal["ERROR", "CRITICAL"]
    message: str


class GitRevision(BaseModel):
    status: Literal["verified", "unknown", "unavailable"]
    commit_sha: CommitSha | None = None
    deployed_at: datetime | None = None


class InvestigationResult(BaseModel):
    stack_traces: tuple[StackTrace, ...] = Field(default=(), exclude_if=lambda value: not value)
    code_search: CodeSearchResult | None = Field(default=None, exclude_if=lambda value: value is None)
    verified_code_evidence: tuple[CodeEvidence, ...] | None = Field(
        default=None, max_length=MAX_CODE_HYPOTHESES * MAX_CODE_CITATIONS, exclude_if=lambda value: value is None,
    )
    code_context: CodeContext | None = Field(default=None, exclude_if=lambda value: value is None)
    git_diff: DeploymentDiff | None = Field(default=None, exclude_if=lambda value: value is None)
    git_revision: GitRevision | None = Field(default=None, exclude_if=lambda value: value is None)
    fallback_reason: FallbackReason | None = None
    agent_metrics: AnalysisMetrics | None = None
    generation_attempts: tuple[GenerationAttempt, ...] = ()
    git: GitSnapshot | None = None
    git_analysis: AgentResult | None = None
    code_analysis: AgentResult | None = Field(default=None, exclude_if=lambda value: value is None)
    api_errors: tuple[ApiEvidence, ...] = ()
    api_analysis: AgentResult | None = None
    report: ReportResponse | None = None
    final_report: Report | None = None
    root_cause_analysis: RootCauseAnalysis | None = None
    analyzed_lines: int
    errors: list[InvestigationErrorLine]


class InvestigationDetail(InvestigationResponse):
    result: InvestigationResult | None

    @property
    def exportable_report(self) -> Report | None:
        if self.status != InvestigationStatus.COMPLETED or self.result is None:
            return None
        report = self.result.final_report
        if report is None or report.context.investigation_id != self.id:
            return None
        if report.context.incident_id is not None and report.context.incident_id != self.incident_id:
            return None
        return report if valid_report_sources(self.result, report) else None
