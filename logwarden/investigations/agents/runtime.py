import asyncio
from dataclasses import dataclass, field

import httpx
from pydantic import BaseModel
from pydantic_ai import (
    Agent, ModelAPIError, ModelHTTPError, Tool, UnexpectedModelBehavior, UsageLimitExceeded, capture_run_messages,
)
from pydantic_ai.capabilities import Hooks
from pydantic_ai.messages import ModelResponse
from pydantic_ai.usage import RunUsage, UsageLimits

from logwarden.core.config import DEFAULT_AGENT_OUTPUT_TOKENS, DEFAULT_AGENT_TIMEOUT_SECONDS
from logwarden.investigations.agents.prompts import AgentSpec
from logwarden.investigations.exceptions import (
    AttemptLimitExceeded, InputSizeLimitExceeded, OutputTokenLimitExceeded,
    ProviderQuotaError, ProviderUnavailableError, ReportGenerationError,
)
from logwarden.investigations.metrics import GenerationDiagnostics, RunBudget, StepCounter, current_step
from logwarden.providers.budgets import ConnectionLimits
from logwarden.providers.contracts import ModelRequest, PriceLimits, ProviderConfigurationError
from logwarden.providers.factory import ModelFactory
from logwarden.providers.privacy import ExternalProviderBlocked, ProviderPrivacy

HTTP_CONNECT_TIMEOUT_SECONDS = 30


@dataclass(frozen=True, slots=True)
class AgentModel:
    factory: ModelFactory = field(repr=False)
    provider: str
    model_name: str
    trust_env: bool = True
    temperature: float | None = None
    max_output_tokens: int = DEFAULT_AGENT_OUTPUT_TOKENS
    connection: ConnectionLimits | None = None
    timeout_seconds: float = DEFAULT_AGENT_TIMEOUT_SECONDS
    privacy: ProviderPrivacy = ProviderPrivacy()
    free_fallback_models: tuple[str, ...] = ()


def _rate_limit_details(response: httpx.Response) -> tuple[bool, bool]:
    try:
        body = response.json()
    except (ValueError, RecursionError):
        return False, False
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict):
        return False, False
    metadata = error.get("metadata")
    source = metadata.get("limit_source") if isinstance(metadata, dict) else None
    shared = isinstance(source, str) and source.startswith(("openrouter_free_tier", "openrouter_account", "openrouter_key"))
    rejected = error.get("code", 429) == 429 and body.get("usage") is None and not body.get("choices")
    return shared, rejected


def _diagnostics(response: ModelResponse, parsed: bool) -> GenerationDiagnostics:
    usage = response.usage
    measured = usage.input_tokens > 0 or usage.output_tokens > 0
    reasoning = usage.details.get("reasoning_tokens")
    if type(reasoning) is not int or not 0 <= reasoning <= usage.output_tokens:
        reasoning = None
    outcome = "parsed" if parsed else "invalid_format"
    if response.finish_reason == "length":
        outcome = "truncated"
    elif response.finish_reason == "content_filter":
        outcome = "filtered"
    elif response.finish_reason == "error":
        outcome = "provider_error"
    return GenerationDiagnostics(
        outcome=outcome,
        input_tokens=usage.input_tokens if measured and usage.input_tokens >= 0 else None,
        output_tokens=usage.output_tokens if measured and usage.output_tokens >= 0 else None,
        reasoning_tokens=reasoning if measured else None,
    )


async def _generate[Output: BaseModel](
    agent: Agent[None, Output], payload: str, provider: str, max_tokens: int, *,
    tool_limit: int, step: StepCounter | None,
) -> Output:
    attempts = 2 if provider.casefold() == "openrouter" and not tool_limit else 1
    limits = UsageLimits(request_limit=tool_limit + 1, tool_calls_limit=tool_limit or None)
    reason = None
    for attempt in range(attempts):
        usage = RunUsage()
        correction = None
        if attempt:
            correction = (
                "The last response was cut off. Use one sentence per field and one item per required list. "
                if reason == "length" else
                "The last response did not match the output schema. Check field names, types and allowed values. "
            ) + (
                "Call the output tool once with all required fields. No extra fields, Markdown or commentary."
            )
        with capture_run_messages() as messages:
            try:
                result = await agent.run(
                    payload, instructions=correction, usage=usage, usage_limits=limits,
                )
            except UsageLimitExceeded:
                raise ReportGenerationError("The agent reached its tool or request limit.") from None
            except UnexpectedModelBehavior:
                result = None
            finally:
                if step is not None and not tool_limit:
                    step.record_tokens(usage.input_tokens, usage.output_tokens)

        response = next((message for message in reversed(messages) if isinstance(message, ModelResponse)), None)
        reason = response.finish_reason if response is not None else None
        if step is not None:
            recorded = step.finishes and step.finishes[-1][0] == step.http_attempts
            if response is not None and step.http_attempts and not recorded:
                step.finishes.append((step.http_attempts, reason or "unknown", _diagnostics(response, result is not None)))
            step.check_deadline()
        if reason == "content_filter":
            raise ReportGenerationError(f"{provider} filtered the response. Review the submitted evidence.")
        if reason == "error":
            raise ReportGenerationError(f"{provider} stopped generation with a provider error.")
        if reason == "length":
            failure = (
                f"{provider} truncated the report at the output limit ({max_tokens} tokens). "
                "Check the profile and investigation limits or choose another model."
            )
        elif result is not None:
            return result.output
        elif response is None:
            raise ReportGenerationError(f"{provider} returned no usable model response.")
        else:
            failure = (
                f"{provider} returned an invalid report format. "
                "Choose a model that supports structured output."
            )
    raise ReportGenerationError(failure)


async def run_agent[Output: BaseModel](
    spec: AgentSpec[Output],
    payload: str,
    *,
    model: AgentModel,
    tools: tuple[Tool, ...] = (),
    code_budget: RunBudget | None = None,
) -> Output:
    step = current_step.get()
    standalone = step is None and code_budget is not None
    if code_budget is not None:
        if step is None:
            step = StepCounter(code_budget)
        else:
            step.code_budget = code_budget
    remaining = None
    if step is not None:
        remaining = step.check_deadline()
        step.check_budget()
        step.prompt_version = spec.name

    limit = min(spec.max_tokens, model.max_output_tokens) if spec.max_tokens is not None else model.max_output_tokens
    max_tokens = step.reserve_output(limit) if step is not None else limit
    prices = None
    allow_model_switch = True
    if model.free_fallback_models:
        prices = PriceLimits(prompt_per_million=0, completion_per_million=0)
    elif step is not None and step.cost_budget is not None:
        prices = PriceLimits(
            prompt_per_million=step.cost_budget.prompt_price,
            completion_per_million=step.cost_budget.completion_price,
        )
    run_limited = remaining is not None and remaining <= model.timeout_seconds
    timeout_seconds = min(model.timeout_seconds, remaining) if remaining is not None else model.timeout_seconds
    timeout = asyncio.timeout(timeout_seconds)
    transport_timeout = httpx.Timeout(min(HTTP_CONNECT_TIMEOUT_SECONDS, timeout_seconds), read=timeout_seconds)
    try:
        async with (
            timeout,
            httpx.AsyncClient(
                timeout=transport_timeout, trust_env=model.trust_env and not model.privacy.local_only,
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
                async def capture_response(response: httpx.Response) -> None:
                    nonlocal allow_model_switch
                    if response.status_code == 429 and model.free_fallback_models:
                        response.headers["x-should-retry"] = "false"
                        await response.aread()
                        shared, rejected = _rate_limit_details(response)
                        allow_model_switch = not shared
                        if rejected:
                            await step.release_rejected_request()
                    if response.is_error:
                        step.record_http_error(response.status_code)
                    cost = await prepared.response_cost(response)
                    if cost is not None:
                        await step.record_cost(cost)

                client.event_hooks["request"].append(step.count_attempt)
                client.event_hooks["response"].append(capture_response)
            settings = prepared.settings
            if model.temperature is not None:
                settings["temperature"] = model.temperature
            capabilities = []
            if tools and step is not None:
                names = {tool.name for tool in tools}

                async def record_response(ctx, *, request_context, response: ModelResponse) -> ModelResponse:
                    step.record_tokens(response.usage.input_tokens, response.usage.output_tokens)
                    if step.http_attempts and any(call.tool_name in names for call in response.tool_calls):
                        step.finishes.append((
                            step.http_attempts, response.finish_reason or "unknown", _diagnostics(response, True),
                        ))
                    step.check_deadline()
                    return response

                capabilities.append(Hooks(after_model_request=record_response))

            agent = Agent(
                prepared.model,
                tools=tools,
                capabilities=capabilities,
                name=spec.name,
                output_type=spec.output_type,
                instructions=spec.instructions,
                model_settings=settings,
                retries=0,
            )
            return await _generate(agent, payload, model.provider, max_tokens, tool_limit=len(tools), step=step)
    except (AttemptLimitExceeded, InputSizeLimitExceeded, OutputTokenLimitExceeded):
        if step is not None and step.last_http_error == 429:
            raise ProviderQuotaError(429, provider=model.provider) from None
        raise
    except ReportGenerationError:
        raise
    except (ProviderConfigurationError, ExternalProviderBlocked) as exc:
        raise ReportGenerationError(str(exc)) from None
    except TimeoutError:
        if run_limited and timeout.expired() and step is not None:
            raise step.deadline_error() from None
        raise ProviderUnavailableError(
            f"{model.provider} analysis timed out after {timeout_seconds:g} seconds.", "timeout",
        ) from None
    except ModelHTTPError as exc:
        if exc.status_code in (402, 429):
            raise ProviderQuotaError(
                exc.status_code, provider=model.provider, allow_model_switch=allow_model_switch,
            ) from None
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
    finally:
        if standalone and step is not None and not step.http_attempts:
            step.adjust_output(-step.request_limit)
