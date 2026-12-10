import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from logwarden.core.config import Settings
from logwarden.db.base import Base
from logwarden.evidence.repository import EvidenceRepository
from logwarden.evidence.service import EvidenceService
from logwarden.incidents.models import Incident
from logwarden.integrations.log_source import LogSourceClient
from logwarden.investigations.models import Investigation


def test_snapshot_survives_rotation_and_belongs_to_one_run(tmp_path):
    """Run on PostgreSQL 18 with LOGWARDEN_TEST_DATABASE_URL (postgresql+psycopg)."""
    url = os.environ.get("LOGWARDEN_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set LOGWARDEN_TEST_DATABASE_URL to run the PostgreSQL snapshot test")
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    with asyncio.Runner(loop_factory=loop_factory) as runner:
        runner.run(check_snapshot(tmp_path, url))


async def check_snapshot(tmp_path, url):
    engine = create_async_engine(url)
    settings = Settings(
        _env_file=None, database_url=url, log_source_root=tmp_path,
        log_sources={"payments": "app.jsonl"},
    )
    center = datetime(2026, 1, 2, 12, tzinfo=timezone.utc)
    record = {
        "timestamp": center.isoformat(), "service_name": "payments",
        "level": "ERROR", "message": "first timeout",
    }
    path = tmp_path / "app.jsonl"
    path.write_text("\n" + json.dumps(record), encoding="utf-8")
    try:
        # The outer transaction rolls back the private schema as well as the data.
        async with engine.connect() as connection:
            schema = "test_evidence_" + uuid4().hex
            await connection.execute(text(f"CREATE SCHEMA {schema}"))
            await connection.execute(text(f"SET LOCAL search_path TO {schema}, pg_catalog"))
            await connection.run_sync(Base.metadata.create_all)
            async with AsyncSession(
                bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False,
            ) as session:
                async with session.begin():
                    incident = Incident(service_name="payments", description="timeouts", error_code=500)
                    session.add(incident)
                    await session.flush()
                    runs = [
                        Investigation(incident_id=incident.id, model_name="test", model_provider="test")
                        for _ in range(2)
                    ]
                    session.add_all(runs)
                service = EvidenceService(EvidenceRepository(session), LogSourceClient(settings))
                first = await service.capture(runs[0].id, center)
                assert first.lines[0].line_number == 2
                assert first.lines[0].raw_line == json.dumps(record)

                record["message"] = "after rotation"
                path.write_text(json.dumps(record), encoding="utf-8")
                second = await service.capture(runs[1].id, center)
                assert second.lines[0].raw_line == json.dumps(record)
                assert second.lines[0].line_number == 1

                path.unlink()
                session.expunge_all()
                assert await service.capture(first.investigation_id, center) == first
                assert await service.get(second.investigation_id) == second
    finally:
        await engine.dispose()
