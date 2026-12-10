from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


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
