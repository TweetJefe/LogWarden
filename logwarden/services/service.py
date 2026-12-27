from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from logwarden.model_profiles.exceptions import ProfileNotFoundError
from logwarden.model_profiles.repository import ProfileRepository
from logwarden.model_profiles.service import snapshot_profile
from logwarden.providers.privacy import ExternalProviderBlocked, ProviderPrivacy
from logwarden.services.exceptions import InvalidLogPathError, ServiceConflictError, ServiceNotFoundError
from logwarden.services.models import Service, ServiceDeployment
from logwarden.services.repository import ServiceRepository
from logwarden.services.schemas import (
    DeploymentCreate, DeploymentResponse, MonitoringStatus, ServiceCreate, ServiceFilters, ServiceResponse, ServiceUpdate,
)


class ServiceRegistry:
    def __init__(self, repository: ServiceRepository, root: Path, *, privacy: ProviderPrivacy = ProviderPrivacy()):
        self.privacy = privacy
        self.profiles = ProfileRepository(repository.session)
        self.repository = repository
        self.root = root

    def _check_path(self, log_path: str) -> None:
        try:
            root = self.root.resolve()
            path = (root / log_path).resolve()
            if not path.is_relative_to(root) or path == root or (path.exists() and not path.is_file()):
                raise InvalidLogPathError()
        except (OSError, RuntimeError, ValueError) as exc:
            raise InvalidLogPathError() from exc

    @asynccontextmanager
    async def _write(self):
        try:
            async with self.repository.session.begin():
                yield
        except IntegrityError as exc:
            constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
            if constraint == "uq_services_name_environment":
                raise ServiceConflictError("Service already exists in this environment") from exc
            if constraint == "fk_services_auto_profile":
                raise ProfileNotFoundError() from exc
            if constraint == "fk_incidents_service_id":
                raise ServiceConflictError("Service has related incidents and cannot be deleted") from exc
            raise

    async def _get(self, service_id: UUID, *, lock: bool = False) -> Service:
        service = await self.repository.get(service_id, lock=lock)
        if service is None:
            raise ServiceNotFoundError()
        return service

    async def _validate_automation(self, service: Service) -> None:
        if service.auto_model_profile_id is not None:
            profile = await snapshot_profile(self.profiles, service.auto_model_profile_id)
            self.privacy.check_model(profile.provider_type, profile.model_name)
            self.privacy.endpoint(profile.provider_type, profile.base_url)
        elif self.privacy.local_only and service.auto_openrouter_model:
            raise ExternalProviderBlocked()

    async def create(self, data: ServiceCreate) -> ServiceResponse:
        await run_in_threadpool(self._check_path, data.log_path)
        async with self._write():
            service = Service(**data.model_dump())
            await self._validate_automation(service)
            await self.repository.save(service)
            return ServiceResponse.model_validate(service)

    async def get(self, service_id: UUID) -> ServiceResponse:
        async with self.repository.session.begin():
            return ServiceResponse.model_validate(await self._get(service_id))

    async def record_deployment(self, service_id: UUID, data: DeploymentCreate) -> DeploymentResponse:
        async with self._write():
            service = await self._get(service_id, lock=True)
            if not service.git_repository:
                raise ServiceConflictError("Connect a Git repository before recording a deployment")
            existing = await self.repository.deployment_at(service_id, data.deployed_at)
            if existing is not None:
                if existing.commit_sha != data.commit_sha or existing.git_repository != service.git_repository:
                    raise ServiceConflictError("Another deployment already exists at this time")
                return DeploymentResponse.model_validate(existing)
            deployment = ServiceDeployment(
                service_id=service_id, git_repository=service.git_repository, **data.model_dump(),
            )
            await self.repository.add_deployment(deployment)
            return DeploymentResponse.model_validate(deployment)

    async def deployments(
        self, service_id: UUID, *, at: datetime | None, limit: int, offset: int,
    ) -> list[DeploymentResponse]:
        async with self.repository.session.begin():
            await self._get(service_id)
            records = await self.repository.deployments(service_id, at=at, limit=limit, offset=offset)
            return [DeploymentResponse.model_validate(row) for row in records]

    async def monitoring_status(self, service_id: UUID) -> MonitoringStatus:
        async with self.repository.session.begin():
            service = await self._get(service_id)
            cursor = await self.repository.get_cursor(service_id)
            status = MonitoringStatus(service_id=service_id, is_monitoring_enabled=service.is_monitoring_enabled)
            if cursor is not None:
                status.byte_offset = cursor.byte_offset
                status.entries_read = cursor.entries_read
                status.invalid_lines = cursor.invalid_lines
                status.last_checked_at = cursor.last_checked_at
                status.last_error = cursor.last_error
            return status

    async def list_services(self, filters: ServiceFilters) -> list[ServiceResponse]:
        async with self.repository.session.begin():
            services = await self.repository.list_services(filters)
            return [ServiceResponse.model_validate(service) for service in services]

    async def update(self, service_id: UUID, data: ServiceUpdate) -> ServiceResponse:
        if data.log_path is not None:
            await run_in_threadpool(self._check_path, data.log_path)
        async with self._write():
            service = await self._get(service_id, lock=True)
            changes = data.model_dump(exclude_unset=True)
            if data.auto_model_profile_id is not None:
                changes["auto_openrouter_model"] = None
            elif data.auto_openrouter_model is not None:
                changes["auto_model_profile_id"] = None
            changes = {key: value for key, value in changes.items() if getattr(service, key) != value}
            if {"name", "environment"} & changes.keys() and await self.repository.has_incidents(service_id):
                raise ServiceConflictError("Cannot change the name or environment of a service with incidents")
            if {"name", "environment", "log_path", "is_monitoring_enabled"} & changes.keys():
                await self.repository.reset_cursor(service_id)
            if "git_repository" in changes and service.git_repository is not None:
                await self.repository.detach_deployments(service.id, datetime.now(UTC))
            if "git_repository" in data.model_fields_set:
                service.git_repository_disabled = data.git_repository is None
            for key, value in changes.items():
                setattr(service, key, value)
            if {"auto_model_profile_id", "auto_openrouter_model"} & changes.keys() or data.auto_investigation:
                with self.repository.session.no_autoflush:
                    await self._validate_automation(service)
            if changes:
                await self.repository.save(service)
            return ServiceResponse.model_validate(service)

    async def delete(self, service_id: UUID) -> None:
        async with self._write():
            await self.repository.delete(await self._get(service_id, lock=True))
