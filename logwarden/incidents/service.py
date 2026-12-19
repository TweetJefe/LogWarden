from uuid import UUID

from sqlalchemy.exc import IntegrityError

from logwarden.incidents.enums import IncidentSource, IncidentStatus
from logwarden.incidents.exceptions import IncidentConflictError, IncidentNotFoundError
from logwarden.incidents.lifecycle import transition
from logwarden.incidents.models import Incident
from logwarden.incidents.repository import IncidentRepository
from logwarden.incidents.schemas import IncidentCreate, IncidentResponse, IncidentStatusChangeResponse, IncidentUpdate
from logwarden.notifications.enums import NotificationKind
from logwarden.notifications.models import Notification
from logwarden.services.exceptions import ServiceConflictError, ServiceNotFoundError
from logwarden.services.repository import ServiceRepository


class IncidentService:

    def __init__(self, repository: IncidentRepository, services: ServiceRepository):
        self.repository = repository
        self.services = services

    async def _resolve_service(self, service_id: UUID | None, name: str | None) -> tuple[UUID | None, str]:
        matches = await self.services.matches(service_id=service_id, name=name)
        if not matches:
            if service_id is not None or name is None:
                raise ServiceNotFoundError()
            return None, name
        if len(matches) > 1:
            raise ServiceConflictError("Multiple environments match this name. Specify service_id")
        service = matches[0]
        if name is not None and name != service.name:
            raise ServiceConflictError("service_name does not match service_id")
        return service.id, service.name

    async def create(self, incident: IncidentCreate) -> IncidentResponse:
        async with self.repository.session.begin():
            service_id, name = await self._resolve_service(incident.service_id, incident.service_name)
            created = await self.repository.create(Incident(
                service_id=service_id,
                service_name=name,
                description=incident.description,
                error_code=incident.error_code,
            ))
            self.repository.session.add(Notification(incident_id=created.id, kind=NotificationKind.INCIDENT_CREATED))
            return IncidentResponse.model_validate(created, from_attributes=True)

    async def _get(self, incident_id: UUID, *, lock: bool = False) -> Incident:
        incident = await self.repository.get_incident_by_id(incident_id, lock=lock)
        if incident is None:
            raise IncidentNotFoundError(incident_id)
        return incident

    async def get_by_id(self, incident_id: UUID) -> IncidentResponse:
        async with self.repository.session.begin():
            return IncidentResponse.model_validate(await self._get(incident_id), from_attributes=True)

    async def get_incidents(
        self, limit: int, offset: int, status: IncidentStatus | None = None,
        service_id: UUID | None = None, group_id: UUID | None = None, source: IncidentSource | None = None,
    ) -> list[IncidentResponse]:
        async with self.repository.session.begin():
            entities = await self.repository.get_incidents(
                limit=limit, offset=offset, status=status, service_id=service_id, group_id=group_id, source=source,
            )
            return [IncidentResponse.model_validate(entity, from_attributes=True) for entity in entities]

    async def update(self, data: IncidentUpdate, incident_id: UUID) -> IncidentResponse:
        async with self.repository.session.begin():
            entity = await self._get(incident_id, lock=True)
            changes = data.model_dump(exclude_unset=True)
            if entity.group_id is not None:
                protected = {"service_id", "service_name", "error_code"} & changes.keys()
                if any(changes[key] != getattr(entity, key) for key in protected):
                    raise IncidentConflictError(incident_id, "Cannot change the source of a detected incident")
            elif data.service_id is not None or (data.service_name and data.service_name != entity.service_name):
                changes["service_id"], changes["service_name"] = await self._resolve_service(
                    data.service_id, data.service_name,
                )
            updated = await self.repository.update(incident=entity, changes=changes)
            return IncidentResponse.model_validate(updated, from_attributes=True)

    async def change_status(
        self, incident_id: UUID, target: IncidentStatus, actor_id: UUID,
    ) -> IncidentResponse:
        async with self.repository.session.begin():
            incident = await self._get(incident_id, lock=True)
            if transition(self.repository, incident, target, actor_id):
                await self.repository.session.flush()
                await self.repository.session.refresh(incident)
            return IncidentResponse.model_validate(incident, from_attributes=True)

    async def status_history(
        self, incident_id: UUID, limit: int, offset: int,
    ) -> list[IncidentStatusChangeResponse]:
        async with self.repository.session.begin():
            await self._get(incident_id)
            changes = await self.repository.status_history(incident_id, limit, offset)
            return [IncidentStatusChangeResponse.model_validate(change) for change in changes]

    async def delete_incident(self, incident_id: UUID) -> None:
        try:
            async with self.repository.session.begin():
                await self.repository.delete(await self._get(incident_id, lock=True))
        except IntegrityError as exc:
            if getattr(exc.orig, "sqlstate", None) == "23503":
                raise IncidentConflictError(incident_id) from exc
            raise
