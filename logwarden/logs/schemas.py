from pydantic import AwareDatetime, BaseModel, Field, field_validator

from logwarden.logs.enums import LogLevel


class LogEntry(BaseModel):
    timestamp: AwareDatetime
    level: LogLevel
    service_name: str = Field(min_length=1, max_length=100)
    message: str = Field(min_length=1)
    trace_id: str | None = None
    status_code: int | None = None
    method: str | None = None
    route: str | None = None

    @field_validator("method", "route", mode="before")
    @classmethod
    def parse_http_text(cls, value: object) -> str | None:
        return value if isinstance(value, str) else None

    @field_validator("status_code", mode="before")
    @classmethod
    def parse_http_status(cls, value: object) -> int | None:
        if isinstance(value, str) and len(value) == 3 and value.isascii() and value.isdigit():
            value = int(value)
        if isinstance(value, int) and 100 <= value <= 599:
            return value
        return None
