import asyncio
import json
import os
import secrets
import socket
import sys
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
import uvicorn
from alembic import command
from alembic.config import Config
from celery.beat import EmbeddedService, Scheduler
from celery.contrib.testing.worker import start_worker

PROJECT = Path(__file__).resolve().parents[2]
REPORT_MODEL = "openai/gpt-4o-mini"
INVALID_CITATION_MODEL = "openai/gpt-4o"


async def openrouter_response(transport, request):
    if request.url.host != "openrouter.ai" or request.url.path != "/api/v1/chat/completions":
        raise AssertionError(f"Unexpected outbound request to {request.url.host}")
    if request.headers.get("authorization") != "Bearer test-only":
        raise AssertionError("Expected the worker's configured OpenRouter key")
    body = json.loads(request.content)
    pending = Path(f"request-{uuid4().hex}.tmp")
    pending.write_bytes(request.content)
    pending.replace(pending.with_suffix(".json"))

    prompt, = [json.loads(message["content"]) for message in body["messages"] if message["role"] == "user"]
    if isinstance(prompt, dict) and "findings" in prompt:
        tokens = 400
        report = {
            "summary": "Pool change and checkout failures may be related",
            "hypotheses": [{
                "explanation": "A smaller pool may have delayed checkout",
                "confidence": "low",
                "finding_ids": ["log-1", "git-1", "api-1"],
            }],
            "next_steps": ["Compare pool usage with the deployment timeline"],
        }
    elif isinstance(prompt, dict) and "http_errors" in prompt:
        tokens = 300
        report = {
            "summary": "Checkout returned HTTP 500",
            "hypotheses": [{
                "explanation": "The checkout endpoint may depend on an unavailable service",
                "confidence": "low",
                "line_numbers": prompt["http_errors"][0]["line_numbers"],
            }],
            "next_steps": ["Compare traces for checkout"],
        }
    elif isinstance(prompt, dict):
        tokens = 200
        report = {
            "summary": "Check the pool change",
            "hypotheses": [{
                "explanation": "Pool size might affect timeouts",
                "confidence": "low",
                "commit_shas": [prompt["commits"][0]["sha"]],
            }],
            "next_steps": ["Compare the deployed revision"],
        }
    else:
        tokens = 100
        citation = {REPORT_MODEL: 3, INVALID_CITATION_MODEL: 2}[body["model"]]
        report = {
            "assessment": "hypotheses",
            "summary": "Database timeout observed",
            "hypotheses": [{
                "explanation": "The connection pool may be saturated",
                "confidence": "low",
                "line_numbers": [citation],
            }],
            "next_steps": ["Check connection pool metrics"],
        }
    function = {"name": body["tools"][0]["function"]["name"], "arguments": json.dumps(report)}
    return httpx.Response(200, json={
        "id": "test", "provider": "OpenAI", "object": "chat.completion", "created": 1720000000,
        "usage": {
            "prompt_tokens": tokens, "completion_tokens": 15, "total_tokens": tokens + 15,
            "cost": tokens / 1_000_000,
        },
        "model": body["model"], "choices": [{
            "index": 0, "finish_reason": "tool_calls",
            "message": {"role": "assistant", "tool_calls": [{"id": "call_1", "type": "function", "function": function}]},
        }],
    })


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


def run_stack(database_url, workspace, credentials, ready, stop):
    os.chdir(workspace)
    os.environ.update(
        DATABASE_URL=database_url, LOG_SOURCE_ROOT=str(workspace), LOG_SOURCES="{}",
        GIT_SOURCE_ROOT=str(workspace / "repositories"), GIT_SOURCES='{"payments":"billing"}',
        GIT_LOOKBACK_HOURS="24", GIT_ANALYSIS_ENABLED="true", API_ANALYSIS_ENABLED="true",
        ROOT_CAUSE_ANALYSIS_ENABLED="true", OPENROUTER_MAX_ATTEMPTS_PER_RUN="4",
        OPENROUTER_MAX_OUTPUT_TOKENS_PER_RUN="4096",
        OPENROUTER_MAX_INPUT_BYTES_PER_RUN="131072",
        OPENROUTER_RUN_TIMEOUT_SECONDS="90", OPENROUTER_MAX_COST_PER_RUN="0.10",
        OPENROUTER_MAX_CONCURRENT_INVESTIGATIONS="3",
        OPENROUTER_MAX_AUTO_INVESTIGATIONS_PER_HOUR="10",
        OPENROUTER_LOCAL_FALLBACK="true",
        OPENROUTER_BUDGET_WARNING_PERCENT="80",
        OPENROUTER_MAX_COST_PER_DAY="2", OPENROUTER_MAX_COST_PER_MONTH="20",
        OPENROUTER_MAX_PROMPT_PRICE_PER_MILLION="2", OPENROUTER_MAX_COMPLETION_PRICE_PER_MILLION="6",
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
    with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", openrouter_response):
        with start_worker(app, pool="solo", concurrency=1, perform_ping_check=False, loglevel="ERROR"):
            beat = EmbeddedService(app, thread=True, scheduler_cls=Scheduler)
            beat.start()
            try:
                asyncio.run(serve(credentials, ready, stop), loop_factory=factory)
            finally:
                beat.stop()
                beat.join(timeout=5)
