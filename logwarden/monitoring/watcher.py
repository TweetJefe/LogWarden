import asyncio
import logging
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from logwarden.detection.engine import detect
from logwarden.incidents.lifecycle import record_detections
from logwarden.incidents.repository import IncidentRepository
from logwarden.investigations.automatic import queue_automatic_investigations
from logwarden.logs.exceptions import LogSourceError
from logwarden.monitoring.models import LogCursor
from logwarden.monitoring.reader import Position, read_batch
from logwarden.providers.privacy import ProviderPrivacy
from logwarden.services.models import Service

logger = logging.getLogger(__name__)
SERVICES_PER_POLL = 50


async def poll_service(
    session: AsyncSession, root: Path, service_id: UUID, *, privacy: ProviderPrivacy = ProviderPrivacy(),
) -> None:
    statement = (
        select(Service)
        .where(Service.id == service_id, Service.is_monitoring_enabled.is_(True))
        .with_for_update(skip_locked=True)
    )
    async with session.begin():
        service = await session.scalar(statement)
        if service is None:
            return

        cursor = await session.get(LogCursor, service.id)
        previous = None
        if cursor is None:
            cursor = LogCursor(service_id=service.id, entries_read=0, invalid_lines=0)
            session.add(cursor)
        else:
            previous = Position(cursor.file_key or "", cursor.byte_offset, cursor.anchor or "", cursor.discarding)

        cursor.last_checked_at = datetime.now(UTC)
        try:
            batch = await asyncio.to_thread(read_batch, root, service.log_path, service.name, previous)
        except LogSourceError as exc:
            if cursor.last_error != str(exc):
                logger.warning("Cannot read log for service %s: %s", service.id, exc)
            cursor.last_error = str(exc)
            return

        events = await detect(session, service.id, batch.entries, cursor.last_checked_at)
        created = await record_detections(IncidentRepository(session), service, events)
        await queue_automatic_investigations(session, service, created, batch.position, privacy)
        cursor.last_error = None
        cursor.file_key = batch.position.file_key
        cursor.byte_offset = batch.position.offset
        cursor.anchor = batch.position.anchor
        cursor.discarding = batch.position.discarding
        cursor.entries_read += len(batch.entries)
        cursor.invalid_lines += batch.invalid_lines


async def poll_logs(
    sessions: async_sessionmaker[AsyncSession], root: Path, *, privacy: ProviderPrivacy = ProviderPrivacy(),
) -> None:
    statement = (
        select(Service.id)
        .outerjoin(LogCursor, LogCursor.service_id == Service.id)
        .where(Service.is_monitoring_enabled.is_(True))
        .order_by(LogCursor.last_checked_at.asc().nulls_first(), Service.id)
        .limit(SERVICES_PER_POLL)
    )
    async with sessions.begin() as session:
        service_ids = list(await session.scalars(statement))

    for service_id in service_ids:
        try:
            async with sessions() as session:
                await poll_service(session, root, service_id, privacy=privacy)
        except Exception:
            logger.exception("Log monitoring failed for service %s", service_id)
