import asyncio
from dataclasses import replace
from functools import partial

from logwarden.investigations.agents.runtime import AgentModel
from logwarden.investigations.exceptions import ProviderQuotaError, ProviderUnavailableError
from logwarden.investigations.metrics import AnalysisTrace, Stage


def route_analyzer(
    analyze, stage: Stage, trace: AnalysisTrace, primary: AgentModel, fallbacks: tuple[AgentModel, ...],
):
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
                timeout = min(model.timeout_seconds, remaining / (len(chain) - index))
                return await analyze(payload, model=replace(model, timeout_seconds=timeout))
            except ProviderQuotaError as exc:
                if last or exc.status_code != 429:
                    raise
                trigger = "http_429"
            except ProviderUnavailableError as exc:
                if last:
                    raise
                trigger = exc.reason

    return run
