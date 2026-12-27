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
from uuid import UUID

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
from logwarden.providers.budgets import ConnectionLimits


class Stage(StrEnum):
    LOG = "log"
    GIT = "git"
    API = "api"
    CODE = "code"
    INVESTIGATOR = "investigator"
    REPORT = "report"


FinishReason = Literal["stop", "length", "tool_call", "content_filter", "error", "unknown"]


class GenerationDiagnostics(Contract):
    http_status: int | None = Field(default=None, ge=400, le=599)
    outcome: Literal["parsed", "invalid_format", "truncated", "filtered", "provider_error"]
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    reasoning_tokens: int | None = Field(default=None, ge=0)


class GenerationAttempt(Contract):
    stage: Stage
    fallback_index: int = Field(ge=0)
    http_attempt: int = Field(gt=0)
    max_tokens: int = Field(gt=0)
    finish_reason: FinishReason
    diagnostics: GenerationDiagnostics | None = Field(default=None, exclude_if=lambda value: value is None)


class ReportedCost(Contract):
    credits: Decimal = Field(ge=0, allow_inf_nan=False)
    attempts: int = Field(ge=1)


class StageMetrics(Contract):
    stage: Stage
    fallback_index: int = Field(default=0, ge=0)
    fallback_trigger: str | None = None
    provider_id: UUID | None = None
    model_provider: str | None = None
    model_name: str | None = None
    status: AgentStatus
    duration_ms: int = Field(ge=0)
    prompt_version: str | None = None
    http_attempts: int = Field(ge=0)
    tool_calls: int = Field(default=0, ge=0, exclude_if=lambda value: value == 0)
    tool_bytes: int = Field(default=0, ge=0, exclude_if=lambda value: value == 0)
    cost: ReportedCost | None = None
    input_bytes: int | None = Field(default=None, ge=0)
    blocked_input_bytes: int | None = Field(default=None, gt=0)
    blocked_cost: Decimal | None = Field(default=None, gt=0)
    blocked_cost_scope: Literal["investigation", "provider", "day", "month"] | None = None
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

    def available_output(self, requested: int, *, retry: bool) -> int:
        available = requested if self.max_output_tokens is None else self.max_output_tokens - self.allocated
        if available < 1 or (retry and available < requested):
            raise OutputTokenLimitExceeded(retry=retry)
        return min(requested, available)


@dataclass(slots=True)
class StepCounter:
    budget: RunBudget
    started_ns: int = field(default_factory=lambda: perf_counter_ns())
    fallback_trigger: str | None = None
    connection: ConnectionLimits | None = None
    connection_budget: RunBudget | None = None
    code_budget: RunBudget | None = None
    tool_calls: int = 0
    tool_bytes: int = 0
    request_limit: int = 0
    accounted_output_tokens: int = 0
    deadline_exceeded: bool = False
    output_limit_blocked: bool = False
    limit_blocked: bool = False
    status: AgentStatus = AgentStatus.FAILED
    prompt_version: str | None = None
    http_attempts: int = 0
    finishes: list[tuple[int, FinishReason, GenerationDiagnostics]] = field(default_factory=list)
    costs: list[Decimal] = field(default_factory=list)
    reserved_cost: Decimal = Decimal(0)
    reserved_on: date | None = None
    blocked_cost_scope: str | None = None
    blocked_cost: Decimal | None = None
    input_bytes: int = 0
    blocked_input_bytes: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None

    @property
    def budgets(self) -> tuple[RunBudget, ...]:
        return tuple(b for b in (self.budget, self.connection_budget, self.code_budget) if b is not None)

    @property
    def cost_budget(self) -> CostBudget | None:
        cost = self.budget.cost
        if cost is not None and cost.connection_only and (self.connection is None or self.connection.max_cost_per_run is None):
            return None
        return cost

    def adjust_output(self, delta: int) -> None:
        for budget in self.budgets:
            budget.allocated += delta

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
        if any(b.max_http_attempts is not None and b.attempts >= b.max_http_attempts for b in self.budgets):
            self.limit_blocked = True
            raise AttemptLimitExceeded(retry=self.http_attempts > 0)

    def reserve_output(self, requested: int) -> int:
        try:
            self.request_limit = min(
                budget.available_output(requested, retry=self.http_attempts > 0) for budget in self.budgets
            )
            self.adjust_output(self.request_limit)
        except OutputTokenLimitExceeded:
            self.output_limit_blocked = True
            raise
        return self.request_limit

    async def count_attempt(self, request) -> None:
        size = len(await request.aread())
        async with self.budget.lock:
            if self.code_budget is None:
                await self._start_attempt(size)
            else:
                async with self.code_budget.lock:
                    await self._start_attempt(size)

    async def _start_attempt(self, size: int) -> None:
        self.check_deadline()
        self.check_budget()
        if any(b.max_input_bytes is not None and b.input_bytes + size > b.max_input_bytes for b in self.budgets):
            self.blocked_input_bytes = size
            raise InputSizeLimitExceeded(retry=self.http_attempts > 0)
        retry = self.http_attempts > 0
        if retry:
            self.reserve_output(self.request_limit)
        if self.cost_budget is not None:
            try:
                await self._reserve_cost(self.cost_budget, size, retry)
            except (Exception, asyncio.CancelledError):
                if retry:
                    self.adjust_output(-self.request_limit)
                raise
        for budget in self.budgets:
            budget.attempts += 1
            budget.input_bytes += size
        self.http_attempts += 1
        self.input_bytes += size
        self.accounted_output_tokens += self.request_limit

    async def _reserve_cost(self, cost: CostBudget, size: int, retry: bool) -> None:
        amount = cost.estimate(size, self.request_limit)
        try:
            self.reserved_on = await cost.reserve(amount, retry=retry, connection=self.connection)
        except CostLimitExceeded as exc:
            self.blocked_cost_scope = exc.scope
            self.blocked_cost = amount
            raise
        try:
            self.check_deadline()
        except RunDeadlineExceeded:
            await cost.settle(amount, Decimal(0), self.reserved_on, connection=self.connection)
            raise
        self.reserved_cost = amount

    @property
    def last_http_error(self) -> int | None:
        if not self.finishes or self.finishes[-1][0] != self.http_attempts:
            return None
        return self.finishes[-1][2].http_status

    def record_http_error(self, status: int) -> None:
        details = GenerationDiagnostics(outcome="provider_error", http_status=status)
        self.finishes.append((self.http_attempts, "error", details))

    async def release_rejected_request(self) -> None:
        self.adjust_output(-self.request_limit)
        self.accounted_output_tokens -= self.request_limit
        if self.cost_budget is not None and self.reserved_cost:
            async with self.budget.lock:
                await self.cost_budget.settle(self.reserved_cost, Decimal(0), self.reserved_on, connection=self.connection)
            self.reserved_cost = Decimal(0)

    async def record_cost(self, actual: Decimal) -> None:
        self.costs.append(actual)
        if self.cost_budget is not None:
            async with self.budget.lock:
                await self.cost_budget.settle(self.reserved_cost, actual, self.reserved_on, connection=self.connection)
            self.reserved_cost = Decimal(0)

    def record_tokens(self, input_tokens: int, output_tokens: int) -> None:
        if input_tokens >= 0 and output_tokens >= 0 and (input_tokens or output_tokens):
            self.input_tokens = (self.input_tokens or 0) + input_tokens
            self.output_tokens = (self.output_tokens or 0) + output_tokens
            if self.http_attempts:
                adjustment = output_tokens - self.request_limit
                self.adjust_output(adjustment)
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
        stage_connections: dict[Stage, ConnectionLimits] | None = None,
    ):
        if run_timeout_seconds is not None and run_timeout_seconds < 1:
            raise ValueError("The run timeout must be positive")
        self._start = perf_counter_ns()
        self._run_timeout_seconds = run_timeout_seconds
        deadline = None if run_timeout_seconds is None else self._start + run_timeout_seconds * 1_000_000_000
        self._budget = RunBudget(
            max_http_attempts, max_output_tokens, max_input_bytes, deadline_ns=deadline, cost=cost_budget,
        )
        self.generation_attempts: list[GenerationAttempt] = []
        self._steps: dict[Stage, list[StageMetrics]] = {}
        self._stage_models = dict(stage_models or {})
        self._connections = dict(stage_connections or {})
        self._connection_budgets: dict[UUID, RunBudget] = {}

    def uses_openrouter(self, stage: Stage) -> bool:
        route = self._stage_models.get(stage)
        return route is None or route[0] == "openrouter"

    def shares_openrouter_quota(self, source: Stage, target: Stage) -> bool:
        if not self.uses_openrouter(source) or not self.uses_openrouter(target):
            return False
        step = self._steps[source][-1]
        if step.blocked_cost_scope in ("day", "month", "investigation"):
            return True
        connection = self._connections.get(target)
        return step.provider_id == (connection.id if connection else None)

    def _counter(self, stage: Stage) -> StepCounter:
        connection = self._connections.get(stage)
        budget = None
        if connection is not None:
            if connection.id not in self._connection_budgets:
                self._connection_budgets[connection.id] = RunBudget(
                    connection.max_http_attempts_per_run, connection.max_output_tokens_per_run,
                    connection.max_input_bytes_per_run,
                )
            budget = self._connection_budgets[connection.id]
        if self.uses_openrouter(stage):
            return StepCounter(self._budget, connection=connection, connection_budget=budget)
        return StepCounter(budget or RunBudget(None, None), connection=connection)

    def advance(
        self, stage: Stage, provider: str, model_name: str, connection: ConnectionLimits, trigger: str,
    ) -> None:
        previous = current_step.get()
        if previous is None:
            raise RuntimeError("Fallback requires an active stage")
        previous.check_deadline()
        self._record(stage, previous, AgentStatus.FAILED)
        self._stage_models[stage] = (provider.casefold(), model_name)
        self._connections[stage] = connection
        counter = self._counter(stage)
        counter.fallback_trigger = trigger
        current_step.set(counter)

    @contextmanager
    def measure(self, stage: Stage) -> Iterator[StepCounter]:
        self._steps[stage] = []
        first = self._counter(stage)
        token = current_step.set(first)
        try:
            yield first
        finally:
            last = current_step.get()
            current_step.reset(token)
            if last is not None:
                self._record(stage, last, first.status)

    def _record(self, stage: Stage, counter: StepCounter, status: AgentStatus) -> None:
        if not counter.http_attempts:
            counter.adjust_output(-counter.request_limit)
        provider, model = self._stage_models.get(stage, (None, None))
        self.generation_attempts.extend(
            GenerationAttempt(
                stage=stage, fallback_index=len(self._steps[stage]), http_attempt=attempt,
                max_tokens=counter.request_limit, finish_reason=reason, diagnostics=diagnostics,
            )
            for attempt, reason, diagnostics in counter.finishes
        )
        self._steps[stage].append(StageMetrics(
            stage=stage, status=status, duration_ms=_elapsed_ms(counter.started_ns),
            fallback_index=len(self._steps[stage]), fallback_trigger=counter.fallback_trigger,
            provider_id=counter.connection.id if counter.connection else None,
            model_provider=provider, model_name=model,
            prompt_version=counter.prompt_version, http_attempts=counter.http_attempts,
            tool_calls=counter.tool_calls, tool_bytes=counter.tool_bytes,
            cost=ReportedCost(credits=sum(counter.costs, Decimal(0)), attempts=len(counter.costs))
            if counter.costs else None,
            input_bytes=counter.input_bytes, blocked_input_bytes=counter.blocked_input_bytes,
            blocked_cost=counter.blocked_cost, blocked_cost_scope=counter.blocked_cost_scope,
            deadline_exceeded=counter.deadline_exceeded,
            limit_blocked=counter.limit_blocked, output_limit_blocked=counter.output_limit_blocked,
            accounted_output_tokens=counter.accounted_output_tokens,
            input_tokens=counter.input_tokens, output_tokens=counter.output_tokens,
        ))

    def snapshot(self) -> AnalysisMetrics:
        steps = tuple(step for stage in Stage for step in self._steps.get(stage, ()))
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
