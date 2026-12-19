from pydantic import SecretStr

from logwarden.investigations.agents.prompts import LOG_ANALYST_V1
from logwarden.investigations.agents.runtime import run_agent
from logwarden.investigations.report_input import encode_lines
from logwarden.investigations.state import PromptLine
from logwarden.reports.schemas import ReportDraft


async def analyze_logs(lines: list[PromptLine], model_name: str, api_key: SecretStr | None) -> ReportDraft:
    return await run_agent(LOG_ANALYST_V1, encode_lines(lines), model_name=model_name, api_key=api_key)
