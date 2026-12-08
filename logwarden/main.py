from fastapi import FastAPI

from logwarden.api.router import api_router
from logwarden.incidents.exception_handlers import (
    incident_conflict_handler,
    incident_not_found_handler,
)
from logwarden.incidents.exceptions import IncidentConflictError, IncidentNotFoundError
from logwarden.investigations.exception_handlers import (
    investigation_conflict_handler,
    investigation_not_found_handler,
)
from logwarden.investigations.exceptions import (
    InvestigationConflictError,
    InvestigationNotFoundError,
)

app = FastAPI()

app.add_exception_handler(IncidentNotFoundError, incident_not_found_handler)
app.add_exception_handler(IncidentConflictError, incident_conflict_handler)
app.add_exception_handler(InvestigationNotFoundError, investigation_not_found_handler)
app.add_exception_handler(InvestigationConflictError, investigation_conflict_handler)

app.include_router(api_router)
