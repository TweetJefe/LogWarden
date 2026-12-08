from pydantic import AwareDatetime, BaseModel, Field

from logwarden.logs.enums import LogLevel


class LogEntry(BaseModel):
    timestamp: AwareDatetime
    level: LogLevel
    service_name: str = Field(min_length=1, max_length=100)
    message: str = Field(min_length=1)
    trace_id: str | None = None
