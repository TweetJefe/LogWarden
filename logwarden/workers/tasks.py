import asyncio
import sys

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from logwarden.core.config import Settings
from logwarden.integrations.git import GitClient
from logwarden.integrations.log_source import LogSourceClient
from logwarden.integrations.openai_compatible import OpenAICompatibleAdapter
from logwarden.monitoring.watcher import poll_logs
from logwarden.workers.celery_app import app
from logwarden.workers.runner import process_one

settings = Settings()
# Every invocation gets its own event loop. Never reuse connections across loops or forks.
engine = create_async_engine(settings.database_url, poolclass=NullPool)
sessions = async_sessionmaker(engine, expire_on_commit=False)


@app.task(name="logwarden.monitor_service_logs")
def monitor_service_logs() -> None:
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    with asyncio.Runner(loop_factory=loop_factory) as runner:
        runner.run(poll_logs(sessions, settings.log_source_root, privacy=settings.provider_privacy))


@app.task(name="logwarden.process_next_investigation")
def process_next_investigation() -> None:
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    with asyncio.Runner(loop_factory=loop_factory) as runner:
        runner.run(process_one(
            sessions, LogSourceClient(settings), openrouter_api_key=settings.openrouter_api_key,
            provider_encryption_key=settings.provider_encryption_key, privacy=settings.provider_privacy,
            ollama_base_url=settings.ollama_base_url,
            openai_compatible=OpenAICompatibleAdapter(
                base_url=settings.openai_compatible_base_url,
                api_key=settings.openai_compatible_api_key,
                output_mode=settings.openai_compatible_output_mode,
            ),
            git_client=GitClient(settings),
            git_analysis_enabled=settings.git_analysis_enabled,
            code_analysis_enabled=settings.code_analysis_enabled,
            api_analysis_enabled=settings.api_analysis_enabled,
            root_cause_analysis_enabled=settings.root_cause_analysis_enabled,
            agent_timeout_seconds=settings.agent_timeout_seconds,
            agent_default_output_tokens=settings.agent_default_output_tokens,
            max_http_attempts=settings.openrouter_max_attempts_per_run,
            max_output_tokens=settings.openrouter_max_output_tokens_per_run,
            max_input_bytes=settings.openrouter_max_input_bytes_per_run,
            run_timeout_seconds=settings.openrouter_run_timeout_seconds,
            max_concurrent=settings.openrouter_max_concurrent_investigations,
            max_auto_per_hour=settings.openrouter_max_auto_investigations_per_hour,
            max_cost=settings.openrouter_max_cost_per_run,
            local_fallback=settings.openrouter_local_fallback,
            budget_warning_percent=settings.openrouter_budget_warning_percent,
            max_daily_cost=settings.openrouter_max_cost_per_day,
            max_monthly_cost=settings.openrouter_max_cost_per_month,
            prompt_price=settings.openrouter_max_prompt_price_per_million,
            completion_price=settings.openrouter_max_completion_price_per_million,
        ))
