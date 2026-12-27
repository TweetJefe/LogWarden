import asyncio
from dataclasses import replace
from functools import partial

from logwarden.investigations.agents.runtime import AgentModel
from logwarden.investigations.exceptions import (
    AttemptLimitExceeded, InputSizeLimitExceeded, OutputTokenLimitExceeded, ProviderQuotaError, ProviderUnavailableError,
)
from logwarden.investigations.metrics import AnalysisTrace, Stage, current_step


def route_analyzer(
    analyze, stage: Stage, trace: AnalysisTrace, primary: AgentModel, fallbacks: tuple[AgentModel, ...],
):
    free_chain = bool(primary.free_fallback_models) and not fallbacks
    if free_chain:
        fallbacks = tuple(replace(primary, model_name=name) for name in primary.free_fallback_models)
    elif fallbacks:
        primary = replace(primary, free_fallback_models=())
        fallbacks = tuple(replace(model, free_fallback_models=()) for model in fallbacks)

    seen = set()
    chain = []
    for model in (primary, *fallbacks):
        key = (model.connection.id if model.connection else None, model.provider, model.model_name)
        if key not in seen:
            chain.append(model)
            seen.add(key)
    if len(chain) == 1:
        return partial(analyze, model=primary)

    async def run(payload):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + primary.timeout_seconds
        trigger = None
        for index, model in enumerate(chain):
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise ProviderUnavailableError("Agent analysis timed out", "timeout")
            last = index == len(chain) - 1
            if trigger is not None:
                if model.connection is None:
                    raise RuntimeError("Fallback profiles require a saved connection")
                trace.advance(stage, model.provider, model.model_name, model.connection, trigger)
            try:
                timeout = remaining if free_chain else min(model.timeout_seconds, remaining / (len(chain) - index))
                return await analyze(payload, model=replace(model, timeout_seconds=timeout))
            except ProviderQuotaError as exc:
                if last or exc.status_code != 429 or not exc.allow_model_switch:
                    raise
                trigger = "http_429"
            except (AttemptLimitExceeded, InputSizeLimitExceeded, OutputTokenLimitExceeded):
                step = current_step.get()
                if free_chain and trigger and step is not None and not step.http_attempts:
                    raise ProviderQuotaError(429, provider=model.provider) from None
                raise
            except ProviderUnavailableError as exc:
                if free_chain or last:
                    raise
                trigger = exc.reason

    return run
