from datetime import UTC, datetime
from uuid import UUID

from logwarden.detection.models import Detection
from logwarden.incidents.enums import IncidentStatus
from logwarden.incidents.exceptions import IncidentConflictError
from logwarden.incidents.models import Incident, IncidentStatusChange
from logwarden.incidents.repository import IncidentRepository
from logwarden.services.models import Service

TRANSITIONS = {
    IncidentStatus.OPEN: {IncidentStatus.ACKNOWLEDGED, IncidentStatus.RESOLVED},
    IncidentStatus.ACKNOWLEDGED: {IncidentStatus.RESOLVED},
    IncidentStatus.RESOLVED: {IncidentStatus.OPEN},
}


def transition(incident: Incident, target: IncidentStatus, actor_id: UUID | None) -> IncidentStatusChange | None:
    previous = incident.status
    if previous == target:
        return None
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
    return IncidentStatusChange(
        incident_id=incident.id, from_status=previous, to_status=target, actor_id=actor_id, changed_at=now,
    )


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
            change = transition(incident, IncidentStatus.OPEN, actor_id=None)
            if change is not None:
                repository.session.add(change)
    return created
