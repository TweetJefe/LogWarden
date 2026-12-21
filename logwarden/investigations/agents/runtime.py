import asyncio

import httpx
from pydantic import BaseModel, SecretStr
from pydantic_ai import Agent, ModelAPIError, ModelHTTPError
from pydantic_ai.models.openrouter import OpenRouterModelSettings
from pydantic_ai.usage import RunUsage, UsageLimits

from logwarden.integrations.openrouter import openrouter_model, response_cost
from logwarden.investigations.agents.prompts import AgentSpec
from logwarden.investigations.exceptions import ProviderQuotaError, ReportGenerationError, RunLimitExceeded
from logwarden.investigations.metrics import current_step

AGENT_TIMEOUT_SECONDS = 60
HTTP_TIMEOUT_SECONDS = 30


async def run_agent[Output: BaseModel](
    spec: AgentSpec[Output],
    payload: str,
    *,
    model_name: str,
    api_key: SecretStr | None,
) -> Output:
    step = current_step.get()
    remaining = None
    if step is not None:
        remaining = step.check_deadline()
        step.check_budget()
        step.prompt_version = spec.name
    if api_key is None or not api_key.get_secret_value().strip():
        raise ReportGenerationError("Set OPENROUTER_API_KEY on the worker to generate an AI report")

    max_tokens = step.reserve_output(spec.max_tokens) if step is not None else spec.max_tokens
    settings = OpenRouterModelSettings(max_tokens=max_tokens)
    if step is not None and step.budget.cost is not None:
        cost_budget = step.budget.cost
        settings["openrouter_provider"] = {"max_price": {
            "prompt": cost_budget.prompt_price, "completion": cost_budget.completion_price, "request": 0,
        }}
    run_limited = remaining is not None and remaining <= AGENT_TIMEOUT_SECONDS
    timeout = asyncio.timeout(remaining if run_limited else AGENT_TIMEOUT_SECONDS)
    try:
        async with (
            timeout,
            httpx.AsyncClient(timeout=HTTP_TIMEOUT_SECONDS) as client,
        ):
            if step is not None:
                async def capture_cost(response: httpx.Response) -> None:
                    cost = await response_cost(response)
                    if cost is not None:
                        await step.record_cost(cost)

                client.event_hooks["request"].append(step.count_attempt)
                client.event_hooks["response"].append(capture_cost)
            agent = Agent(
                openrouter_model(model_name, api_key, client),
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
    except TimeoutError:
        if run_limited and timeout.expired() and step is not None:
            raise step.deadline_error() from None
        raise ReportGenerationError("OpenRouter analysis timed out") from None
    except ModelHTTPError as exc:
        if exc.status_code in (402, 429):
            raise ProviderQuotaError(exc.status_code) from None
        raise ReportGenerationError(f"OpenRouter request failed (HTTP {exc.status_code})") from None
    except ModelAPIError:
        raise ReportGenerationError("OpenRouter request failed") from None
    except Exception:
        raise ReportGenerationError("OpenRouter could not produce a valid incident report") from None
