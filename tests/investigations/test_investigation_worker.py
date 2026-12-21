import asyncio
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from logwarden.core.config import Settings
from logwarden.db.base import Base
from logwarden.incidents.models import Incident
from logwarden.incidents.repository import IncidentRepository
from logwarden.integrations.git import GitClient
from logwarden.integrations.log_source import LogSourceClient
from logwarden.investigations.cost_budget import CostChange
from logwarden.investigations.exceptions import InvestigationConflictError, ReportGenerationError
from logwarden.investigations.models import Investigation
from logwarden.investigations.repository import InvestigationRepository
from logwarden.investigations.service import InvestigationService
from logwarden.model_profiles.repository import ProfileRepository
from logwarden.reports.schemas import ReportDraft
from logwarden.workers.runner import claim_next, process_one, save_cost
from tests.support.git_history import build_history


def test_investigation_worker_lifecycle(tmp_path, monkeypatch):
    url = os.environ.get("LOGWARDEN_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set LOGWARDEN_TEST_DATABASE_URL to run the PostgreSQL worker test")
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    with asyncio.Runner(loop_factory=loop_factory) as runner:
        runner.run(check_lifecycle(tmp_path, url, monkeypatch))


async def check_lifecycle(tmp_path, url, monkeypatch):
    engine = create_async_engine(url)
    settings = Settings(
        _env_file=None, database_url=url, log_source_root=tmp_path,
        log_sources={"payments": "app.jsonl"}, git_source_root=tmp_path, git_sources={"payments": "billing"},
    )
    source = LogSourceClient(settings)
    try:
        # All sessions share one outer transaction so the private schema rolls back.
        async with engine.connect() as connection:
            schema = "test_worker_" + uuid4().hex
            await connection.execute(text(f"CREATE SCHEMA {schema}"))
            await connection.execute(text(f"SET LOCAL search_path TO {schema}, pg_catalog"))
            await connection.run_sync(Base.metadata.create_all)
            sessions = async_sessionmaker(
                connection, join_transaction_mode="create_savepoint", expire_on_commit=False,
            )
            async with sessions() as session:
                async with session.begin():
                    incident = Incident(service_name="payments", description="failure", error_code=500)
                    session.add(incident)
                    await session.flush()
                    first, second = [
                        Investigation(incident_id=incident.id, model_name="test", model_provider="test")
                        for _ in range(2)
                    ]
                    session.add_all([first, second])
                incident_id = incident.id
                first_id, second_id = first.id, second.id
                occurred_at = incident.created_at
                service = InvestigationService(
                    InvestigationRepository(session), IncidentRepository(session), ProfileRepository(session),
                )
                started = await service.start(first_id)
                assert started.status == "pending" and started.queued_at is not None
                assert (await service.start(first_id)).queued_at == started.queued_at
                with pytest.raises(InvestigationConflictError):
                    await service.delete(first_id)

                # Simulate a worker disappearing immediately after it claimed this run.
                claim = await claim_next(session)
                assert claim.investigation_id == first_id and claim.incident_id == incident_id
                assert await claim_next(session) is None
                async with session.begin():
                    first.lease_until = datetime.now(timezone.utc) - timedelta(seconds=1)

                path = tmp_path / "app.jsonl"
                records = [
                    json.dumps({"timestamp": occurred_at.isoformat(), "service_name": "payments",
                                "level": level, "message": level, "method": "GET", "route": "/billing",
                                "status_code": 503 if level == "INFO" else 200})
                    for level in ("INFO", "ERROR", "CRITICAL")
                ]
                path.write_text("\n".join(records), encoding="utf-8")
                await process_one(sessions, source, git_client=GitClient(settings))
                session.expire_all()
                detail = await service.get_by_id(started.id)
                assert detail.status == "completed" and detail.finished_at >= detail.started_at
                assert detail.result.analyzed_lines == 3
                assert detail.result.agent_metrics is None
                row, = detail.result.api_errors
                assert row.line_number == 1 and row.status_code == 503
                assert detail.result.api_analysis is None
                assert detail.result.git.status == "unavailable" and not detail.result.git.commits
                assert [(e.line_number, e.level) for e in detail.result.errors] == [(2, "ERROR"), (3, "CRITICAL")]
                assert (await service.start(started.id)).status == "completed"
                path.unlink()
                await process_one(sessions, source)
                assert (await service.get_by_id(started.id)).result == detail.result

                await service.start(second_id)
                await process_one(sessions, source)
                session.expire_all()
                failed = await service.get_by_id(second_id)
                assert failed.status == "failed" and failed.finished_at is not None
                assert failed.result is None and failed.error_message

                path.write_text("\n".join(records), encoding="utf-8")
                async with session.begin():
                    ai_runs = [
                        Investigation(incident_id=incident_id, model_provider="openrouter", model_name="vendor/model")
                        for _ in range(3)
                    ]
                    session.add_all(ai_runs)
                no_key_id, ready_id, partial_id = [run.id for run in ai_runs]
                await service.start(no_key_id)
                await process_one(sessions, source)
                missing_key = await service.get_by_id(no_key_id)
                assert missing_key.status == "failed" and "OPENROUTER_API_KEY" in missing_key.error_message
                assert missing_key.result.errors and missing_key.result.report is None
                step, = missing_key.result.agent_metrics.steps
                assert step.status == "failed" and step.http_attempts == 0 and step.input_tokens is None

                async with session.begin():
                    recovery = Investigation(incident_id=incident_id, model_provider="openrouter", model_name="vendor/model")
                    session.add(recovery)
                await service.start(recovery.id)
                old_claim = await claim_next(session, Decimal("0.10"))
                await save_cost(sessions, old_claim, CostChange(Decimal("0.10"), Decimal("0.10")))
                async with session.begin():
                    recovery.lease_until = datetime.now(timezone.utc) - timedelta(seconds=1)
                with monkeypatch.context() as patch:
                    send = AsyncMock(side_effect=AssertionError("Budget exhausted"))
                    patch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
                    await process_one(sessions, source, openrouter_api_key=SecretStr("test-key"), local_fallback=False)
                    send.assert_not_awaited()
                with pytest.raises(ReportGenerationError):
                    await save_cost(sessions, old_claim, CostChange(Decimal("0"), Decimal("-0.10")))
                session.expire_all()
                recovered = await service.get_by_id(old_claim.investigation_id)
                assert recovered.status == "failed"
                budget = recovered.result.agent_metrics
                assert budget.max_cost == budget.accounted_cost == Decimal("0.10")
                assert budget.steps[0].blocked_cost > 0 and budget.steps[0].http_attempts == 0

                async def fake_analyze(lines, model):
                    assert model.model_name == "vendor/model" and model.provider == "OpenRouter"
                    return ReportDraft(
                        assessment="hypotheses", summary="Timeout observed",
                        hypotheses=[{"explanation": "Possible timeout", "confidence": "low", "line_numbers": [2]}],
                        next_steps=["Check upstream latency"],
                    )

                monkeypatch.setattr("logwarden.workers.runner.analyze_logs", fake_analyze)
                build_history(tmp_path / "billing", [(occurred_at - timedelta(minutes=5), "Adjust pool")])
                git_call = AsyncMock(side_effect=ReportGenerationError("private response"))
                monkeypatch.setattr("logwarden.workers.runner.analyze_git", git_call)
                await service.start(ready_id)
                await process_one(
                    sessions, source, openrouter_api_key=SecretStr("test-key"), git_client=GitClient(settings),
                )
                ready = await service.get_by_id(ready_id)
                assert ready.status == "completed"
                assert ready.result.report.hypotheses[0].line_numbers == [2]
                assert ready.result.report.analyzed_line_numbers == [1, 2, 3]
                assert ready.result.git.commits and ready.result.git_analysis is None
                assert [section.source for section in ready.result.final_report.sections] == ["log"]
                git_call.assert_not_awaited()
                assert ready.result.api_analysis is None and ready.result.api_errors == detail.result.api_errors

                await service.start(partial_id)
                await process_one(
                    sessions, source, openrouter_api_key=SecretStr("test-key"), git_client=GitClient(settings),
                    git_analysis_enabled=True,
                )
                partial = await service.get_by_id(partial_id)
                git_call.assert_awaited_once()
                assert partial.status == "completed" and partial.error_message is None
                assert partial.result.report == ready.result.report
                assert partial.result.git_analysis.status == "failed"
                assert [step.status for step in partial.result.agent_metrics.steps] == [
                    "completed", "failed", "completed",
                ]
                log, git = partial.result.final_report.sections
                assert log.summary == ready.result.report.summary
                assert git.source == "git" and git.status == "failed" and not git.findings
                assert "private response" not in partial.model_dump_json()
    finally:
        await engine.dispose()
