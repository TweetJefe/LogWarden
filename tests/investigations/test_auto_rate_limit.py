import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError
from sqlalchemy import func, update

from logwarden.core.config import Settings
from logwarden.incidents.models import Incident
from logwarden.investigations.investigation_status import InvestigationStatus as Status
from logwarden.investigations.models import Investigation
from logwarden.workers.runner import claim_next, process_one

pytestmark = pytest.mark.anyio


def test_hourly_limit_settings(monkeypatch):
    key = "OPENROUTER_MAX_AUTO_INVESTIGATIONS_PER_HOUR"
    monkeypatch.delenv(key, raising=False)
    assert Settings(_env_file=None, database_url="test").openrouter_max_auto_investigations_per_hour == 10
    monkeypatch.setenv(key, "0")
    assert Settings(_env_file=None, database_url="test").openrouter_max_auto_investigations_per_hour == 0
    monkeypatch.setenv(key, "-1")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, database_url="test")


async def enqueue(sessions, order, *, automatic=True, provider="openrouter"):
    queued_at = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=order)
    async with sessions.begin() as session:
        incident = Incident(service_name=f"service-{order}", description="failure", error_code=500)
        session.add(incident)
        await session.flush()
        run = Investigation(
            incident_id=incident.id, model_provider=provider, model_name=f"model-{order}",
            queued_at=queued_at,
        )
        if automatic:
            run.triggered_at = queued_at
            run.trigger_log_path = "app.jsonl"
            run.trigger_offset = 100
            run.trigger_anchor = "a" * 64
        session.add(run)
        await session.flush()
        return run.id


async def claim(sessions, limit=1):
    async with sessions() as session:
        return await claim_next(session, max_auto_per_hour=limit)


async def test_workers_share_one_slot_across_services_and_models(sessions):
    ids = {await enqueue(sessions, i) for i in range(3)}
    barrier = asyncio.Barrier(3)

    async def worker():
        await barrier.wait()
        return await claim(sessions)

    async with asyncio.timeout(10):
        results = await asyncio.gather(*(worker() for _ in ids))
    winner, = [result for result in results if result is not None]
    ids.remove(winner.investigation_id)
    assert await claim(sessions) is None
    async with sessions() as session:
        for run_id in ids:
            run = await session.get(Investigation, run_id)
            assert run.status == Status.PENDING and run.queued_at is not None
            assert run.started_at is run.lease_until is None


@pytest.mark.parametrize("status", [Status.COMPLETED, Status.FAILED])
async def test_next_run_waits_for_rolling_window(sessions, status):
    first = await enqueue(sessions, 1, provider="OpenRouter")
    second = await enqueue(sessions, 2)
    assert (await claim(sessions)).investigation_id == first
    async with sessions.begin() as session:
        await session.execute(update(Investigation).where(Investigation.id == first).values(
            started_at=func.now() - timedelta(minutes=59), status=status, lease_until=None, finished_at=func.now(),
        ))
    assert await claim(sessions) is None
    async with sessions.begin() as session:
        await session.execute(update(Investigation).where(Investigation.id == first).values(
            started_at=func.now() - timedelta(hours=1),
        ))
    assert (await claim(sessions)).investigation_id == second


async def test_backlog_keeps_manual_and_local_runs_available(sessions):
    first = await enqueue(sessions, 1)
    waiting = await enqueue(sessions, 2)
    manual = await enqueue(sessions, 3, automatic=False)
    local = await enqueue(sessions, 4, provider="local")
    assert (await claim(sessions)).investigation_id == first
    assert (await claim(sessions)).investigation_id == manual
    assert (await claim(sessions)).investigation_id == local
    assert await claim(sessions) is None
    assert (await claim(sessions, limit=2)).investigation_id == waiting


async def test_expired_lease_recovers_without_using_another_slot(sessions):
    recovering = await enqueue(sessions, 2)
    original = await claim(sessions)
    assert original.investigation_id == recovering
    waiting = await enqueue(sessions, 1)
    async with sessions.begin() as session:
        run = await session.get(Investigation, recovering)
        started_at = run.started_at
        run.lease_until = started_at - timedelta(seconds=1)
    recovered = await claim(sessions)
    assert recovered.investigation_id == recovering
    async with sessions() as session:
        assert (await session.get(Investigation, recovering)).started_at == started_at
    assert await claim(sessions) is None
    assert (await claim(sessions, limit=2)).investigation_id == waiting


async def test_zero_pauses_new_auto_runs_before_evidence_collection(sessions, monkeypatch):
    run_id = await enqueue(sessions, 1)
    capture = AsyncMock()
    monkeypatch.setattr("logwarden.workers.runner.EvidenceService.capture", capture)
    await process_one(sessions, AsyncMock(), max_auto_per_hour=0)
    capture.assert_not_awaited()
    assert (await claim(sessions)).investigation_id == run_id
