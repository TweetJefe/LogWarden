from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from logwarden.evidence.items import GitEvidence
from logwarden.services.schemas import DeploymentCreate, RepositoryPath


class GitContext(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    git_repository: RepositoryPath | None
    deployment: DeploymentCreate | None = None
    previous_deployment: DeploymentCreate | None = None


class GitSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["available", "unavailable"]
    window_start: AwareDatetime
    window_end: AwareDatetime
    commits: tuple[GitEvidence, ...] = ()
    truncated: bool = False


class EvidenceLine(BaseModel):
    line_number: int
    raw_line: str


class EvidenceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    investigation_id: UUID
    service_name: str
    git_context: GitContext | None = Field(default=None, exclude=True)
    source_path: str
    window_start: datetime
    window_end: datetime
    matched_count: int
    lines: list[EvidenceLine]
    created_at: datetime
