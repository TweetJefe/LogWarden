from uuid import UUID


class IncidentNotFoundError(Exception):
    def __init__(self, incident_id: UUID):
        self.incident_id = incident_id
        super().__init__("Incident not found")


class IncidentConflictError(Exception):
    def __init__(self, incident_id: UUID, message: str = "Incident has related investigations and cannot be deleted"):
        self.incident_id = incident_id
        super().__init__(message)
