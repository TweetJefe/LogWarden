from datetime import UTC, datetime
from uuid import UUID

from logwarden.detection.models import Detection
from logwarden.incidents.enums import IncidentStatus
from logwarden.incidents.exceptions import IncidentConflictError
from logwarden.incidents.models import Incident, IncidentStatusChange
from logwarden.incidents.repository import IncidentRepository
from logwarden.notifications.enums import NotificationKind
from logwarden.notifications.models import Notification
from logwarden.services.models import Service

TRANSITIONS = {
    IncidentStatus.OPEN: {IncidentStatus.ACKNOWLEDGED, IncidentStatus.RESOLVED},
    IncidentStatus.ACKNOWLEDGED: {IncidentStatus.RESOLVED},
    IncidentStatus.RESOLVED: {IncidentStatus.OPEN},
}


def transition(
    repository: IncidentRepository, incident: Incident, target: IncidentStatus, actor_id: UUID | None,
) -> bool:
    previous = incident.status
    if previous == target:
        return False
    if target not in TRANSITIONS[previous]:
        raise IncidentConflictError(incident.id, f"Cannot change status from {previous} to {target}")

    now = datetime.now(UTC)
    incident.status = target
    incident.updated_at = now
    if target == IncidentStatus.OPEN:
        incident.acknowledged_at = None
        incident.resolved_at = None
    elif target == IncidentStatus.ACKNOWLEDGED:
        incident.acknowledged_at = now
    else:
        incident.resolved_at = now
    kind = {
        IncidentStatus.OPEN: NotificationKind.INCIDENT_REOPENED,
        IncidentStatus.ACKNOWLEDGED: NotificationKind.INCIDENT_ACKNOWLEDGED,
        IncidentStatus.RESOLVED: NotificationKind.INCIDENT_RESOLVED,
    }[target]
    repository.session.add(Notification(incident_id=incident.id, kind=kind))
    repository.session.add(IncidentStatusChange(
        incident_id=incident.id, from_status=previous, to_status=target, actor_id=actor_id, changed_at=now,
    ))
    return True


async def record_detections(
    repository: IncidentRepository, service: Service, events: list[Detection],
) -> list[Incident]:
    created = []
    if not events:
        return created
    groups = {event.group_id: event for event in events}
    group_ids = list(groups)
    summaries = await repository.group_totals(service.id, group_ids)
    existing = await repository.lock_groups(service.id, group_ids)
    for group_id, first, last, count in summaries:
        incident = existing.get(group_id)
        if incident is None:
            event = groups[group_id]
            incident = Incident(
                service_id=service.id,
                group_id=group_id,
                service_name=service.name,
                description=event.rule_name,
                error_code=event.status_code,
                first_seen_at=first,
                last_seen_at=last,
                occurrence_count=count,
            )
            repository.session.add(incident)
            created.append(incident)
            continue
        if count <= incident.occurrence_count:
            continue
        incident.first_seen_at = first
        incident.last_seen_at = last
        incident.occurrence_count = count
        if incident.status == IncidentStatus.RESOLVED:
            transition(repository, incident, IncidentStatus.OPEN, actor_id=None)
    if created:
        await repository.session.flush()
        repository.session.add_all(
            Notification(incident_id=item.id, kind=NotificationKind.INCIDENT_CREATED) for item in created
        )
    return created
