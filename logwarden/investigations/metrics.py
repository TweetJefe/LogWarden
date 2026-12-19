from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum
from time import perf_counter_ns

from pydantic import Field

from logwarden.investigations.agents.contracts import AgentStatus, Contract
from logwarden.investigations.exceptions import AttemptLimitExceeded


class Stage(StrEnum):
    LOG = "log"
    GIT = "git"
    API = "api"
    INVESTIGATOR = "investigator"
    REPORT = "report"


class StageMetrics(Contract):
    stage: Stage
    status: AgentStatus
    duration_ms: int = Field(ge=0)
    prompt_version: str | None = None
    http_attempts: int = Field(ge=0)
    limit_blocked: bool = False
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)


class AnalysisMetrics(Contract):
    duration_ms: int = Field(ge=0)
    steps: tuple[StageMetrics, ...]
    max_http_attempts: int | None = Field(default=None, ge=1)


@dataclass(slots=True)
class AttemptBudget:
    limit: int | None
    used: int = 0

    def __post_init__(self):
        if self.limit is not None and self.limit < 1:
            raise ValueError("The HTTP attempt limit must be positive")


@dataclass(slots=True)
class StepCounter:
    budget: AttemptBudget
    limit_blocked: bool = False
    status: AgentStatus = AgentStatus.FAILED
    prompt_version: str | None = None
    http_attempts: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None

    def check_budget(self) -> None:
        if self.budget.limit is not None and self.budget.used >= self.budget.limit:
            self.limit_blocked = True
            raise AttemptLimitExceeded(retry=self.http_attempts > 0)

    async def count_attempt(self, request) -> None:
        self.check_budget()
        self.budget.used += 1
        self.http_attempts += 1

    def record_tokens(self, input_tokens: int, output_tokens: int) -> None:
        if input_tokens >= 0 and output_tokens >= 0 and (input_tokens or output_tokens):
            self.input_tokens = input_tokens
            self.output_tokens = output_tokens


current_step: ContextVar[StepCounter | None] = ContextVar("logwarden_step", default=None)


def _elapsed_ms(start: int) -> int:
    return (perf_counter_ns() - start) // 1_000_000


class AnalysisTrace:
    def __init__(self, *, max_http_attempts: int | None = None):
        self._budget = AttemptBudget(max_http_attempts)
        self._start = perf_counter_ns()
        self._steps: dict[Stage, StageMetrics] = {}

    @contextmanager
    def measure(self, stage: Stage) -> Iterator[StepCounter]:
        counter = StepCounter(self._budget)
        token = current_step.set(counter)
        start = perf_counter_ns()
        try:
            yield counter
        finally:
            current_step.reset(token)
            self._steps[stage] = StageMetrics(
                stage=stage, status=counter.status, duration_ms=_elapsed_ms(start),
                prompt_version=counter.prompt_version, http_attempts=counter.http_attempts,
                limit_blocked=counter.limit_blocked,
                input_tokens=counter.input_tokens, output_tokens=counter.output_tokens,
            )

    def snapshot(self) -> AnalysisMetrics:
        return AnalysisMetrics(
            duration_ms=_elapsed_ms(self._start), max_http_attempts=self._budget.limit,
            steps=tuple(self._steps[stage] for stage in Stage if stage in self._steps),
        )
