from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from logwarden.evidence.code import CodeContext, frame_hint
from logwarden.evidence.filters import SENSITIVE
from logwarden.evidence.items import CommitSha
from logwarden.evidence.stack_trace import StackTrace

MAX_SYMBOLS = 6
MAX_MATCHES = 40


def valid_symbol(value: str) -> bool:
    return len(value) <= 128 and value.replace("$", "_").isidentifier() and not SENSITIVE.search(value)


def validate_symbol(value: str) -> str:
    if not valid_symbol(value):
        raise ValueError("Expected a single non-sensitive identifier")
    return value


Symbol = Annotated[str, AfterValidator(validate_symbol)]
MatchKind = Literal["class_definition", "function_definition", "call", "reference"]


class CodeSearchQuery(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    symbols: tuple[Symbol, ...] = Field(min_length=1, max_length=MAX_SYMBOLS)


class SymbolMatch(BaseModel):
    model_config = ConfigDict(frozen=True)

    symbol: Symbol
    kind: MatchKind
    path: str
    line_number: int = Field(gt=0)


class CodeSearchResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    commit_sha: CommitSha
    symbols: tuple[Symbol, ...]
    status: Literal["available", "unavailable"]
    matches: tuple[SymbolMatch, ...] = Field(default=(), max_length=MAX_MATCHES)
    truncated: bool = False


def query_from_frames(code: CodeContext, traces: tuple[StackTrace, ...]) -> CodeSearchQuery | None:
    symbols = {}
    for location in code.locations:
        for trace in traces:
            if trace.log_line_number not in location.log_line_numbers:
                continue
            for frame in trace.frames:
                if not frame.function or frame.line_number != location.line_number:
                    continue
                hint = frame_hint(frame, trace.language)
                if not hint or (location.path != hint and not location.path.endswith("/" + hint)):
                    continue
                parts = frame.function.split(".")[-2:]
                if trace.language == "jvm" and len(parts) == 2:
                    parts = [*parts[0].split("$"), parts[1]]
                for name in reversed(parts):
                    if valid_symbol(name) and name not in ("self", "this", "cls"):
                        symbols[name] = None
                        if len(symbols) == MAX_SYMBOLS:
                            return CodeSearchQuery(symbols=tuple(symbols))
    return CodeSearchQuery(symbols=tuple(symbols)) if symbols else None
