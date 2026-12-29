from fastapi import APIRouter

from logwarden.audit.router import router as audit_router
from logwarden.auth.router import router as auth_router
from logwarden.detection.router import router as detection_router
from logwarden.evidence.router import router as evidence_router
from logwarden.git_integrations.router import router as git_connection_router
from logwarden.health.router import router as health_router
from logwarden.incidents.router import router as incident_router
from logwarden.investigations.router import router as investigation_router
from logwarden.model_profiles.router import router as profile_router
from logwarden.notifications.router import router as notification_router
from logwarden.providers.router import router as provider_router
from logwarden.services.router import router as service_router
from logwarden.users.router import router as user_router

v1_router = APIRouter(prefix="/api/v1")
v1_router.include_router(auth_router)
v1_router.include_router(audit_router)
v1_router.include_router(user_router)
v1_router.include_router(provider_router)
v1_router.include_router(git_connection_router)
v1_router.include_router(profile_router)
v1_router.include_router(service_router)
v1_router.include_router(detection_router)
v1_router.include_router(incident_router)
v1_router.include_router(investigation_router)
v1_router.include_router(evidence_router)
v1_router.include_router(notification_router)

api_router = APIRouter()
api_router.include_router(health_router)
api_router.include_router(v1_router)
