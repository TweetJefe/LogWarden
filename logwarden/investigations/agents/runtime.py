import asyncio

import httpx
from pydantic import BaseModel, SecretStr
from pydantic_ai import Agent, ModelAPIError, ModelHTTPError
from pydantic_ai.usage import UsageLimits

from logwarden.integrations.openrouter import openrouter_model
from logwarden.investigations.agents.prompts import AgentSpec
from logwarden.investigations.exceptions import ReportGenerationError

AGENT_TIMEOUT_SECONDS = 60
HTTP_TIMEOUT_SECONDS = 30


async def run_agent[Output: BaseModel](
    spec: AgentSpec[Output],
    payload: str,
    *,
    model_name: str,
    api_key: SecretStr | None,
) -> Output:
    if api_key is None or not api_key.get_secret_value().strip():
        raise ReportGenerationError("Set OPENROUTER_API_KEY on the worker to generate an AI report")

    try:
        async with (
            asyncio.timeout(AGENT_TIMEOUT_SECONDS),
            httpx.AsyncClient(timeout=HTTP_TIMEOUT_SECONDS) as client,
        ):
            agent = Agent(
                openrouter_model(model_name, api_key, client),
                name=spec.name,
                output_type=spec.output_type,
                instructions=spec.instructions,
                model_settings={"max_tokens": spec.max_tokens},
                retries=0,
            )
            result = await agent.run(payload, usage_limits=UsageLimits(request_limit=1))
            return result.output
    except TimeoutError:
        raise ReportGenerationError("OpenRouter analysis timed out") from None
    except ModelHTTPError as exc:
        raise ReportGenerationError(f"OpenRouter request failed (HTTP {exc.status_code})") from None
    except ModelAPIError:
        raise ReportGenerationError("OpenRouter request failed") from None
    except Exception:
        raise ReportGenerationError("OpenRouter could not produce a valid incident report") from None
