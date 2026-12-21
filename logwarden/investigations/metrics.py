import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import StrEnum
from time import perf_counter_ns
from typing import Literal

from pydantic import Field

from logwarden.investigations.agents.contracts import AgentStatus, Contract
from logwarden.investigations.cost_budget import CostBudget
from logwarden.investigations.exceptions import (
    AttemptLimitExceeded,
    CostLimitExceeded,
    InputSizeLimitExceeded,
    OutputTokenLimitExceeded,
    RunDeadlineExceeded,
)


class Stage(StrEnum):
    LOG = "log"
    GIT = "git"
    API = "api"
    INVESTIGATOR = "investigator"
    REPORT = "report"


class ReportedCost(Contract):
    credits: Decimal = Field(ge=0, allow_inf_nan=False)
    attempts: int = Field(ge=1)


class StageMetrics(Contract):
    stage: Stage
    model_provider: str | None = None
    model_name: str | None = None
    status: AgentStatus
    duration_ms: int = Field(ge=0)
    prompt_version: str | None = None
    http_attempts: int = Field(ge=0)
    cost: ReportedCost | None = None
    input_bytes: int | None = Field(default=None, ge=0)
    blocked_input_bytes: int | None = Field(default=None, gt=0)
    blocked_cost: Decimal | None = Field(default=None, gt=0)
    blocked_cost_scope: Literal["investigation", "day", "month"] | None = None
    limit_blocked: bool = False
    deadline_exceeded: bool = False
    output_limit_blocked: bool = False
    accounted_output_tokens: int = Field(default=0, ge=0)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)


class AnalysisMetrics(Contract):
    duration_ms: int = Field(ge=0)
    steps: tuple[StageMetrics, ...]
    cost: ReportedCost | None = None
    max_http_attempts: int | None = Field(default=None, ge=1)
    max_output_tokens: int | None = Field(default=None, ge=1)
    max_input_bytes: int | None = Field(default=None, ge=1)
    run_timeout_seconds: int | None = Field(default=None, ge=1)
    max_cost: Decimal | None = Field(default=None, ge=0)
    max_daily_cost: Decimal | None = Field(default=None, ge=0)
    max_monthly_cost: Decimal | None = Field(default=None, ge=0)
    accounted_cost: Decimal | None = Field(default=None, ge=0)


@dataclass(slots=True)
class RunBudget:
    max_http_attempts: int | None
    max_output_tokens: int | None
    max_input_bytes: int | None = None
    deadline_ns: int | None = None
    cost: CostBudget | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    input_bytes: int = 0
    attempts: int = 0
    allocated: int = 0

    def __post_init__(self):
        if self.max_http_attempts is not None and self.max_http_attempts < 1:
            raise ValueError("The HTTP attempt limit must be positive")
        if self.max_output_tokens is not None and self.max_output_tokens < 1:
            raise ValueError("The output token limit must be positive")
        if self.max_input_bytes is not None and self.max_input_bytes < 1:
            raise ValueError("The input byte limit must be positive")

    def reserve(self, requested: int, *, retry: bool) -> int:
        available = requested if self.max_output_tokens is None else self.max_output_tokens - self.allocated
        if available < 1 or (retry and available < requested):
            raise OutputTokenLimitExceeded(retry=retry)
        amount = min(requested, available)
        self.allocated += amount
        return amount


@dataclass(slots=True)
class StepCounter:
    budget: RunBudget
    request_limit: int = 0
    accounted_output_tokens: int = 0
    deadline_exceeded: bool = False
    output_limit_blocked: bool = False
    limit_blocked: bool = False
    status: AgentStatus = AgentStatus.FAILED
    prompt_version: str | None = None
    http_attempts: int = 0
    costs: list[Decimal] = field(default_factory=list)
    reserved_cost: Decimal = Decimal(0)
    reserved_on: date | None = None
    blocked_cost_scope: str | None = None
    blocked_cost: Decimal | None = None
    input_bytes: int = 0
    blocked_input_bytes: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None

    def deadline_error(self) -> RunDeadlineExceeded:
        self.deadline_exceeded = True
        return RunDeadlineExceeded(attempted=self.http_attempts > 0)

    def check_deadline(self) -> float | None:
        if self.budget.deadline_ns is None:
            return None
        remaining = self.budget.deadline_ns - perf_counter_ns()
        if remaining <= 0:
            raise self.deadline_error()
        return remaining / 1_000_000_000

    def check_budget(self) -> None:
        if self.budget.max_http_attempts is not None and self.budget.attempts >= self.budget.max_http_attempts:
            self.limit_blocked = True
            raise AttemptLimitExceeded(retry=self.http_attempts > 0)

    def reserve_output(self, requested: int) -> int:
        try:
            self.request_limit = self.budget.reserve(requested, retry=self.http_attempts > 0)
        except OutputTokenLimitExceeded:
            self.output_limit_blocked = True
            raise
        return self.request_limit

    async def count_attempt(self, request) -> None:
        size = len(await request.aread())
        async with self.budget.lock:
            await self._start_attempt(size)

    async def _start_attempt(self, size: int) -> None:
        self.check_deadline()
        self.check_budget()
        limit = self.budget.max_input_bytes
        if limit is not None and self.budget.input_bytes + size > limit:
            self.blocked_input_bytes = size
            raise InputSizeLimitExceeded(retry=self.http_attempts > 0)
        retry = self.http_attempts > 0
        if retry:
            self.reserve_output(self.request_limit)
        if self.budget.cost is not None:
            try:
                await self._reserve_cost(self.budget.cost, size, retry)
            except (Exception, asyncio.CancelledError):
                if retry:
                    self.budget.allocated -= self.request_limit
                raise
        self.budget.attempts += 1
        self.budget.input_bytes += size
        self.http_attempts += 1
        self.input_bytes += size
        self.accounted_output_tokens += self.request_limit

    async def _reserve_cost(self, cost: CostBudget, size: int, retry: bool) -> None:
        amount = cost.estimate(size, self.request_limit)
        try:
            self.reserved_on = await cost.reserve(amount, retry=retry)
        except CostLimitExceeded as exc:
            self.blocked_cost_scope = exc.scope
            self.blocked_cost = amount
            raise
        try:
            self.check_deadline()
        except RunDeadlineExceeded:
            await cost.settle(amount, Decimal(0), self.reserved_on)
            raise
        self.reserved_cost = amount

    async def record_cost(self, actual: Decimal) -> None:
        self.costs.append(actual)
        if self.budget.cost is not None:
            async with self.budget.lock:
                await self.budget.cost.settle(self.reserved_cost, actual, self.reserved_on)
            self.reserved_cost = Decimal(0)

    def record_tokens(self, input_tokens: int, output_tokens: int) -> None:
        if input_tokens >= 0 and output_tokens >= 0 and (input_tokens or output_tokens):
            self.input_tokens = input_tokens
            self.output_tokens = output_tokens
            if self.http_attempts:
                adjustment = output_tokens - self.request_limit
                self.budget.allocated += adjustment
                self.accounted_output_tokens += adjustment


current_step: ContextVar[StepCounter | None] = ContextVar("logwarden_step", default=None)


def _elapsed_ms(start: int) -> int:
    return (perf_counter_ns() - start) // 1_000_000


class AnalysisTrace:
    def __init__(
        self, *, max_http_attempts: int | None = None, max_output_tokens: int | None = None,
        max_input_bytes: int | None = None, run_timeout_seconds: int | None = None,
        cost_budget: CostBudget | None = None,
        stage_models: dict[Stage, tuple[str, str]] | None = None,
    ):
        if run_timeout_seconds is not None and run_timeout_seconds < 1:
            raise ValueError("The run timeout must be positive")
        self._start = perf_counter_ns()
        self._run_timeout_seconds = run_timeout_seconds
        deadline = None if run_timeout_seconds is None else self._start + run_timeout_seconds * 1_000_000_000
        self._budget = RunBudget(
            max_http_attempts, max_output_tokens, max_input_bytes, deadline_ns=deadline, cost=cost_budget,
        )
        self._steps: dict[Stage, StageMetrics] = {}
        self._stage_models = stage_models or {}

    def uses_openrouter(self, stage: Stage) -> bool:
        route = self._stage_models.get(stage)
        return route is None or route[0] == "openrouter"

    @contextmanager
    def measure(self, stage: Stage) -> Iterator[StepCounter]:
        provider, model = self._stage_models.get(stage, (None, None))
        counter = StepCounter(self._budget if self.uses_openrouter(stage) else RunBudget(None, None))
        token = current_step.set(counter)
        start = perf_counter_ns()
        try:
            yield counter
        finally:
            current_step.reset(token)
            if not counter.http_attempts:
                counter.budget.allocated -= counter.request_limit
            self._steps[stage] = StageMetrics(
                stage=stage, status=counter.status, duration_ms=_elapsed_ms(start),
                model_provider=provider, model_name=model,
                prompt_version=counter.prompt_version, http_attempts=counter.http_attempts,
                cost=ReportedCost(credits=sum(counter.costs, Decimal(0)), attempts=len(counter.costs))
                if counter.costs else None,
                input_bytes=counter.input_bytes, blocked_input_bytes=counter.blocked_input_bytes,
                blocked_cost=counter.blocked_cost, blocked_cost_scope=counter.blocked_cost_scope,
                deadline_exceeded=counter.deadline_exceeded,
                limit_blocked=counter.limit_blocked, output_limit_blocked=counter.output_limit_blocked,
                accounted_output_tokens=counter.accounted_output_tokens,
                input_tokens=counter.input_tokens, output_tokens=counter.output_tokens,
            )

    def snapshot(self) -> AnalysisMetrics:
        steps = tuple(self._steps[stage] for stage in Stage if stage in self._steps)
        costs = [step.cost for step in steps if step.cost is not None]
        total = None
        if costs:
            total = ReportedCost(
                credits=sum((cost.credits for cost in costs), Decimal(0)),
                attempts=sum(cost.attempts for cost in costs),
            )
        budget = self._budget.cost
        return AnalysisMetrics(
            duration_ms=_elapsed_ms(self._start), max_http_attempts=self._budget.max_http_attempts,
            max_output_tokens=self._budget.max_output_tokens, max_input_bytes=self._budget.max_input_bytes,
            run_timeout_seconds=self._run_timeout_seconds,
            max_cost=budget.limit if budget else None,
            max_daily_cost=budget.periods.day if budget else None,
            max_monthly_cost=budget.periods.month if budget else None,
            accounted_cost=budget.accounted if budget else None,
            steps=steps, cost=total,
        )
