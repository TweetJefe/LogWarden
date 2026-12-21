import asyncio
from dataclasses import dataclass, field

import httpx
from pydantic import BaseModel
from pydantic_ai import Agent, ModelAPIError, ModelHTTPError
from pydantic_ai.usage import RunUsage, UsageLimits

from logwarden.investigations.agents.prompts import AgentSpec
from logwarden.investigations.exceptions import (
    ProviderQuotaError, ProviderUnavailableError, ReportGenerationError, RunLimitExceeded,
)
from logwarden.investigations.metrics import current_step
from logwarden.providers.budgets import ConnectionLimits
from logwarden.providers.contracts import ModelRequest, PriceLimits, ProviderConfigurationError
from logwarden.providers.factory import ModelFactory
from logwarden.providers.privacy import ExternalProviderBlocked, ProviderPrivacy

AGENT_TIMEOUT_SECONDS = 60
HTTP_TIMEOUT_SECONDS = 30


@dataclass(frozen=True, slots=True)
class AgentModel:
    factory: ModelFactory = field(repr=False)
    provider: str
    model_name: str
    trust_env: bool = True
    temperature: float | None = None
    max_output_tokens: int | None = None
    connection: ConnectionLimits | None = None
    timeout_seconds: float | None = None
    privacy: ProviderPrivacy = ProviderPrivacy()


async def run_agent[Output: BaseModel](
    spec: AgentSpec[Output],
    payload: str,
    *,
    model: AgentModel,
) -> Output:
    step = current_step.get()
    remaining = None
    if step is not None:
        remaining = step.check_deadline()
        step.check_budget()
        step.prompt_version = spec.name

    limit = min(spec.max_tokens, model.max_output_tokens) if model.max_output_tokens is not None else spec.max_tokens
    max_tokens = step.reserve_output(limit) if step is not None else limit
    prices = None
    if step is not None and step.cost_budget is not None:
        prices = PriceLimits(
            prompt_per_million=step.cost_budget.prompt_price,
            completion_per_million=step.cost_budget.completion_price,
        )
    timeout_seconds = model.timeout_seconds or AGENT_TIMEOUT_SECONDS
    run_limited = remaining is not None and remaining <= timeout_seconds
    timeout = asyncio.timeout(remaining if run_limited else timeout_seconds)
    try:
        async with (
            timeout,
            httpx.AsyncClient(
                timeout=HTTP_TIMEOUT_SECONDS, trust_env=model.trust_env and not model.privacy.local_only,
                follow_redirects=False,
            ) as client,
        ):
            if model.privacy.local_only:
                model.privacy.check_model(model.provider, model.model_name)
                client.event_hooks["request"].append(model.privacy.guard_request)
            request = ModelRequest(
                provider=model.provider, model_name=model.model_name, max_tokens=max_tokens, price_limits=prices,
            )
            prepared = model.factory.create(request, client=client)
            if step is not None:
                async def capture_cost(response: httpx.Response) -> None:
                    cost = await prepared.response_cost(response)
                    if cost is not None:
                        await step.record_cost(cost)

                client.event_hooks["request"].append(step.count_attempt)
                client.event_hooks["response"].append(capture_cost)
            settings = prepared.settings
            if model.temperature is not None:
                settings["temperature"] = model.temperature
            agent = Agent(
                prepared.model,
                name=spec.name,
                output_type=spec.output_type,
                instructions=spec.instructions,
                model_settings=settings,
                retries=0,
            )
            usage = RunUsage()
            try:
                result = await agent.run(payload, usage=usage, usage_limits=UsageLimits(request_limit=1))
            finally:
                if step is not None:
                    step.record_tokens(usage.input_tokens, usage.output_tokens)
            if step is not None:
                step.check_deadline()
            return result.output
    except RunLimitExceeded:
        raise
    except (ProviderConfigurationError, ExternalProviderBlocked) as exc:
        raise ReportGenerationError(str(exc)) from None
    except TimeoutError:
        if run_limited and timeout.expired() and step is not None:
            raise step.deadline_error() from None
        raise ProviderUnavailableError(f"{model.provider} analysis timed out", "timeout") from None
    except ModelHTTPError as exc:
        if exc.status_code in (402, 429):
            raise ProviderQuotaError(exc.status_code, provider=model.provider) from None
        message = f"{model.provider} request failed (HTTP {exc.status_code})"
        if exc.status_code == 408 or 500 <= exc.status_code < 600:
            raise ProviderUnavailableError(message, f"http_{exc.status_code}") from None
        raise ReportGenerationError(message) from None
    except (ModelAPIError, httpx.TransportError) as exc:
        cause = exc
        while cause is not None:
            if isinstance(cause, httpx.TransportError):
                reason = "timeout" if isinstance(cause, httpx.TimeoutException) else "network"
                raise ProviderUnavailableError(f"{model.provider} request failed", reason) from None
            cause = cause.__cause__
        raise ReportGenerationError(f"{model.provider} request failed") from None
    except Exception:
        raise ReportGenerationError(f"{model.provider} could not produce a valid incident report") from None
