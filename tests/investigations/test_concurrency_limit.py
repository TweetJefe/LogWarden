import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError
from sqlalchemy import func, update

from logwarden.core.config import Settings
from logwarden.investigations.exceptions import ReportGenerationError
from logwarden.investigations.investigation_status import InvestigationStatus as Status
from logwarden.investigations.metrics import Stage
from logwarden.investigations.models import Investigation
from logwarden.workers import runner
from tests.investigations.worker_queue import enqueue

pytestmark = pytest.mark.anyio


def test_concurrency_settings(monkeypatch):
    key = "OPENROUTER_MAX_CONCURRENT_INVESTIGATIONS"
    monkeypatch.delenv(key, raising=False)
    assert Settings(_env_file=None, database_url="test").openrouter_max_concurrent_investigations == 3
    for limit in (0, 7):
        monkeypatch.setenv(key, str(limit))
        assert Settings(_env_file=None, database_url="test").openrouter_max_concurrent_investigations == limit
    monkeypatch.setenv(key, "-1")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, database_url="test")


async def claim(sessions, limit=1, hourly=10):
    async with sessions() as session:
        return await runner.claim_next(session, max_concurrent=limit, max_auto_per_hour=hourly)


async def finish(sessions, run_id, status):
    async with sessions.begin() as session:
        await session.execute(update(Investigation).where(Investigation.id == run_id).values(
            status=status, lease_until=None, finished_at=func.clock_timestamp(),
        ))


async def test_workers_share_two_slots_across_services_models_and_sources(sessions):
    ids = {await enqueue(sessions, i, automatic=i % 2 == 0) for i in range(6)}
    barrier = asyncio.Barrier(len(ids))

    async def worker():
        await barrier.wait()
        return await claim(sessions, limit=2)

    async with asyncio.timeout(10):
        results = await asyncio.gather(*(worker() for _ in ids))
    claimed = [result.investigation_id for result in results if result]
    assert len(claimed) == len(set(claimed)) == 2
    assert await claim(sessions, limit=2) is None
    async with sessions() as session:
        for run_id in ids.difference(claimed):
            run = await session.get(Investigation, run_id)
            assert run.status == Status.PENDING
            assert run.lease_until is run.started_at is None
    await finish(sessions, claimed[0], Status.COMPLETED)
    assert await claim(sessions, limit=1) is None
    assert (await claim(sessions, limit=2)).investigation_id in ids.difference(claimed)


@pytest.mark.parametrize("automatic", [False, True])
async def test_full_limit_only_allows_local_runs(sessions, automatic):
    first = await enqueue(sessions, 1, automatic=automatic, provider="OpenRouter")
    waiting = await enqueue(sessions, 2, automatic=not automatic)
    local = await enqueue(sessions, 3, provider="local")
    assert (await claim(sessions)).investigation_id == first
    assert (await claim(sessions)).investigation_id == local
    assert await claim(sessions) is None
    await finish(sessions, first, Status.FAILED)
    assert (await claim(sessions)).investigation_id == waiting


async def test_concurrency_counts_only_active_openrouter_stages(sessions):
    mixed = await enqueue(sessions, 1, provider="ollama", automatic=False)
    cloud = await enqueue(sessions, 2, automatic=False)
    async with sessions.begin() as session:
        run = await session.get(Investigation, mixed)
        run.agent_profiles = {"git": {"provider_type": "openrouter"}}
    async with sessions() as session:
        local = await runner.claim_next(session, max_concurrent=0, stages=(Stage.LOG,))
        assert local.investigation_id == mixed
    assert (await claim(sessions, limit=1)).investigation_id == cloud


async def test_hourly_fallback_respects_concurrent_limit(sessions):
    await enqueue(sessions, 1)
    manual = await enqueue(sessions, 2, automatic=False)
    await enqueue(sessions, 3, automatic=False)
    assert (await claim(sessions, hourly=0)).investigation_id == manual
    assert await claim(sessions, hourly=0) is None


async def test_recovery_needs_concurrency_but_no_hourly_slot(sessions):
    recovering = await enqueue(sessions, 2)
    original = await claim(sessions)
    async with sessions.begin() as session:
        run = await session.get(Investigation, recovering)
        run.lease_until = func.now() - timedelta(seconds=1)
    manual = await enqueue(sessions, 1, automatic=False)
    assert (await claim(sessions)).investigation_id == manual
    await enqueue(sessions, 0)
    assert await claim(sessions) is None
    await finish(sessions, manual, Status.COMPLETED)
    recovered = await claim(sessions, hourly=0)
    assert recovered.investigation_id == original.investigation_id == recovering
    assert recovered.lease_until > original.lease_until


async def test_zero_pauses_manual_and_automatic_only(sessions, monkeypatch):
    manual = await enqueue(sessions, 1, automatic=False)
    automatic = await enqueue(sessions, 2)
    capture = AsyncMock()
    monkeypatch.setattr(runner.EvidenceService, "capture", capture)
    await runner.process_one(sessions, AsyncMock(), max_concurrent=0)
    capture.assert_not_awaited()
    local = await enqueue(sessions, 3, provider="local")
    assert (await claim(sessions, limit=0)).investigation_id == local
    assert (await claim(sessions, limit=2)).investigation_id == manual
    assert (await claim(sessions, limit=2)).investigation_id == automatic


async def test_running_workflow_holds_slot_until_failure(sessions, monkeypatch):
    first = await enqueue(sessions, 1)
    second = await enqueue(sessions, 2, automatic=False)
    started = asyncio.Event()
    release = asyncio.Event()

    async def workflow(*args, **kwargs):
        started.set()
        await release.wait()
        raise ReportGenerationError("test failure")

    capture = AsyncMock(return_value=SimpleNamespace(lines=[]))
    monkeypatch.setattr(runner.EvidenceService, "capture", capture)
    monkeypatch.setattr(runner, "run_investigation", workflow)
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        group.create_task(runner.process_one(sessions, AsyncMock(), max_concurrent=1))
        await started.wait()
        try:
            async with asyncio.timeout(3):
                await runner.process_one(sessions, AsyncMock(), max_concurrent=1)
            capture.assert_awaited_once_with(first, occurred_at=None)
        finally:
            release.set()
    assert (await claim(sessions)).investigation_id == second


@pytest.mark.parametrize("seconds", [300, 600])
async def test_lease_leaves_room_to_finish_after_analysis(sessions, seconds):
    await enqueue(sessions, 1)
    async with sessions() as session:
        claim = await runner.claim_next(session, run_timeout_seconds=seconds)
        run = await session.get(Investigation, claim.investigation_id)
        assert claim.lease_until - run.started_at == timedelta(seconds=seconds) + runner.LEASE_GRACE
        assert claim.lease_deadline > asyncio.get_running_loop().time() + seconds


async def test_expired_lease_before_analysis_prevents_model_call(sessions, monkeypatch):
    await enqueue(sessions, 1)
    workflow = AsyncMock()
    monkeypatch.setattr(runner, "LEASE_DURATION", timedelta(0))
    monkeypatch.setattr(runner.EvidenceService, "capture", AsyncMock(return_value=SimpleNamespace(lines=[])))
    monkeypatch.setattr(runner, "run_investigation", workflow)
    await runner.process_one(sessions, AsyncMock(), max_concurrent=1)
    workflow.assert_not_awaited()


async def test_workflow_is_cancelled_at_lease_deadline(sessions, monkeypatch):
    first = await enqueue(sessions, 1)
    second = await enqueue(sessions, 2)
    cancelled = asyncio.Event()

    async def workflow(*args, **kwargs):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    monkeypatch.setattr(runner, "LEASE_DURATION", timedelta(seconds=1))
    monkeypatch.setattr(runner.EvidenceService, "capture", AsyncMock(return_value=SimpleNamespace(lines=[])))
    monkeypatch.setattr(runner, "run_investigation", workflow)
    async with asyncio.timeout(5):
        await runner.process_one(sessions, AsyncMock(), max_concurrent=1)
    assert cancelled.is_set()
    async with sessions() as session:
        run = await session.get(Investigation, first)
        assert run.status == Status.FAILED and run.lease_until is None
    assert (await claim(sessions)).investigation_id == second
