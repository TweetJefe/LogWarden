import asyncio
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from logwarden.core.config import Settings
from logwarden.db.base import Base
from logwarden.incidents.models import Incident
from logwarden.incidents.repository import IncidentRepository
from logwarden.integrations.log_source import LogSourceClient
from logwarden.investigations.exceptions import InvestigationConflictError
from logwarden.investigations.models import Investigation
from logwarden.investigations.repository import InvestigationRepository
from logwarden.investigations.service import InvestigationService
from logwarden.workers.runner import claim_next, process_one


def test_investigation_worker_lifecycle(tmp_path):
    url = os.environ.get("LOGWARDEN_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set LOGWARDEN_TEST_DATABASE_URL to run the PostgreSQL worker test")
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    with asyncio.Runner(loop_factory=loop_factory) as runner:
        runner.run(check_lifecycle(tmp_path, url))


async def check_lifecycle(tmp_path, url):
    engine = create_async_engine(url)
    settings = Settings(
        _env_file=None, database_url=url, log_source_root=tmp_path,
        log_sources={"payments": "app.jsonl"},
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
                first_id, second_id = first.id, second.id
                occurred_at = incident.created_at
                service = InvestigationService(InvestigationRepository(session), IncidentRepository(session))
                started = await service.start(first_id)
                assert started.status == "pending" and started.queued_at is not None
                assert (await service.start(first_id)).queued_at == started.queued_at
                with pytest.raises(InvestigationConflictError):
                    await service.delete(first_id)

                # Simulate a worker disappearing immediately after it claimed this run.
                claim = await claim_next(session)
                assert claim[0] == first_id
                assert await claim_next(session) is None
                async with session.begin():
                    first.lease_until = datetime.now(timezone.utc) - timedelta(seconds=1)

                path = tmp_path / "app.jsonl"
                records = [
                    json.dumps({"timestamp": occurred_at.isoformat(), "service_name": "payments",
                                "level": level, "message": level})
                    for level in ("INFO", "ERROR", "CRITICAL")
                ]
                path.write_text("\n".join(records), encoding="utf-8")
                await process_one(sessions, source)
                session.expire_all()
                detail = await service.get_by_id(started.id)
                assert detail.status == "completed" and detail.finished_at >= detail.started_at
                assert detail.result.analyzed_lines == 3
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
    finally:
        await engine.dispose()
