from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict

from logwarden.evidence.items import GitEvidence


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
    source_path: str
    window_start: datetime
    window_end: datetime
    matched_count: int
    lines: list[EvidenceLine]
    created_at: datetime
