import asyncio
import base64
import os
import secrets
import socket
import sys
from pathlib import Path
from unittest.mock import patch

import httpx
import uvicorn
from alembic import command
from alembic.config import Config
from celery.beat import EmbeddedService, Scheduler
from celery.contrib.testing.worker import start_worker

from tests.e2e.model_server import provider_response

PROJECT = Path(__file__).resolve().parents[2]


async def serve(credentials, ready, stop):
    from logwarden.cli import _create_admin
    from logwarden.db.database import engine
    from logwarden.main import app
    from logwarden.users.schemas import UserCreate

    await _create_admin(UserCreate(**credentials))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", loop="none"))
        serving = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            while not server.started:
                if serving.done():
                    await serving
                    raise RuntimeError("API stopped during startup")
                await asyncio.sleep(0.02)
            ready.send(f"http://127.0.0.1:{port}")
            while not stop.is_set() and not serving.done():
                await asyncio.sleep(0.1)
        finally:
            server.should_exit = True
            await serving
            await engine.dispose()


def run_stack(database_url, workspace, credentials, ready, stop, mode):
    code_analyst = mode in ("code_analyst", "code_limited")
    code_tools = code_analyst or mode == "code_tools"
    attempts = "7" if code_analyst else "6" if code_tools else "4"
    os.chdir(workspace)
    os.environ.update(
        DATABASE_URL=database_url, LOG_SOURCE_ROOT=str(workspace), LOG_SOURCES="{}",
        GIT_SOURCE_ROOT=str(workspace / "repositories"), GIT_SOURCES='{"payments":"billing"}',
        GIT_LOOKBACK_HOURS="24", GIT_ANALYSIS_ENABLED="true", API_ANALYSIS_ENABLED="true",
        GIT_CODE_TOOLS_ENABLED=str(code_tools), GIT_CONTEXT_INCLUDE_CODE=str(code_tools),
        GIT_DIFF_INCLUDE_CODE="false", GIT_CODE_ALLOWED_PATHS="[]", GIT_CODE_DENIED_PATHS='["restricted"]',
        GIT_CODE_MAX_TOOL_CALLS="2", GIT_CODE_MAX_TOOL_BYTES="4096",
        GIT_CODE_MAX_HTTP_ATTEMPTS="1" if mode == "code_limited" else "5",
        GIT_CODE_MAX_INPUT_BYTES="131072", GIT_CODE_MAX_OUTPUT_TOKENS="5400",
        CODE_ANALYSIS_ENABLED=str(code_analyst), ROOT_CAUSE_ANALYSIS_ENABLED="true",
        OPENROUTER_MAX_ATTEMPTS_PER_RUN=attempts,
        OPENROUTER_MAX_OUTPUT_TOKENS_PER_RUN="8192" if code_analyst else "4096",
        OPENROUTER_MAX_INPUT_BYTES_PER_RUN="131072",
        OPENROUTER_RUN_TIMEOUT_SECONDS="90", OPENROUTER_MAX_COST_PER_RUN="0.10",
        OPENROUTER_MAX_CONCURRENT_INVESTIGATIONS="3",
        OPENROUTER_MAX_AUTO_INVESTIGATIONS_PER_HOUR="10",
        OPENROUTER_LOCAL_FALLBACK="true",
        OPENROUTER_BUDGET_WARNING_PERCENT="80",
        OPENROUTER_MAX_COST_PER_DAY="2", OPENROUTER_MAX_COST_PER_MONTH="20",
        OPENROUTER_MAX_PROMPT_PRICE_PER_MILLION="2", OPENROUTER_MAX_COMPLETION_PRICE_PER_MILLION="6",
        LLM_LOCAL_ONLY="false", PROVIDER_ENCRYPTION_KEY=base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
        JWT_SECRET_KEY=secrets.token_hex(32), OPENROUTER_API_KEY="test-only",
        REDIS_URL="memory://", CELERY_BROKER_URL="memory://",
        CELERY_BROKER_READ_URL="memory://", CELERY_BROKER_WRITE_URL="memory://",
        LOGIN_ACCOUNT_LIMIT="5", LOGIN_IP_LIMIT="30", JWT_ACCESS_TOKEN_EXPIRE_MINUTES="15",
    )
    config = Config(str(PROJECT / "alembic.ini"))
    config.set_main_option("script_location", str(PROJECT / "migrations"))
    command.upgrade(config, "head")

    from logwarden.workers.tasks import app

    app.conf.beat_schedule = {
        name: {**entry, "schedule": 0.5} for name, entry in app.conf.beat_schedule.items()
    }
    factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", provider_response):
        with start_worker(app, pool="solo", concurrency=1, perform_ping_check=False, loglevel="ERROR"):
            beat = EmbeddedService(app, thread=True, scheduler_cls=Scheduler)
            beat.start()
            try:
                asyncio.run(serve(credentials, ready, stop), loop_factory=factory)
            finally:
                beat.stop()
                beat.join(timeout=5)
