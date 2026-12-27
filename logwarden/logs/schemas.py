from pydantic import AliasChoices, AliasPath, AwareDatetime, BaseModel, Field, field_validator

from logwarden.logs.enums import LogLevel


class LogEntry(BaseModel):
    timestamp: AwareDatetime
    level: LogLevel
    service_name: str = Field(min_length=1, max_length=100)
    message: str = Field(min_length=1)
    stack_trace: str | None = Field(
        default=None, exclude=True, repr=False,
        validation_alias=AliasChoices(
            "stack_trace", "stacktrace", "stackTrace", "traceback", "exc_info", "stack",
            "exception.stacktrace", "error.stack_trace", AliasPath("error", "stack_trace"), AliasPath("error", "stack"),
            AliasPath("exception", "stacktrace"), "exception",
        ),
    )
    trace_id: str | None = None
    status_code: int | None = None
    method: str | None = None
    route: str | None = None

    @field_validator("method", "route", "stack_trace", mode="before")
    @classmethod
    def parse_optional_text(cls, value: object) -> str | None:
        return value if isinstance(value, str) else None

    @field_validator("status_code", mode="before")
    @classmethod
    def parse_http_status(cls, value: object) -> int | None:
        if isinstance(value, str) and len(value) == 3 and value.isascii() and value.isdigit():
            value = int(value)
        if isinstance(value, int) and 100 <= value <= 599:
            return value
        return None
