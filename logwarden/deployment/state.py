from enum import StrEnum
from typing import Self
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from logwarden.deployment.bundle import Release
from logwarden.deployment.diagnostics import DiagnosticIssue, ServerDiagnostics
from logwarden.deployment.docker_runtime import DockerRuntime
from logwarden.deployment.schemas import DeploymentPlan
from logwarden.deployment.services import StartedServices
from logwarden.users.enums import AdminBootstrapStatus


class DeploymentStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    AWAITING_ADMIN = "awaiting_admin"
    UP_TO_DATE = "up_to_date"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class DeploymentStep(StrEnum):
    CONNECT = "connect"
    DIAGNOSTICS = "diagnostics"
    PREPARE_DOCKER = "prepare_docker"
    CONFIGURE = "configure"
    UPLOAD = "upload"
    START_SERVICES = "start_services"
    BOOTSTRAP = "bootstrap"
    VERIFY = "verify"


class ConfigurationStatus(StrEnum):
    CREATED = "created"
    REUSED = "reused"


class FailureCode(StrEnum):
    CONNECTION = "connection"
    TUNNEL_FAILED = "tunnel_failed"
    HOST_KEY = "host_key"
    HOST_KEY_CHANGED = "host_key_changed"
    CREDENTIAL_STORE = "credential_store"
    AUTHENTICATION = "authentication"
    TIMEOUT = "timeout"
    UNSUPPORTED_SERVER = "unsupported_server"
    PERMISSION_DENIED = "permission_denied"
    COMMAND_FAILED = "command_failed"
    BUNDLE_INVALID = "bundle_invalid"
    CHECKSUM_MISMATCH = "checksum_mismatch"
    RELEASE_CONFLICT = "release_conflict"
    TRANSFER_FAILED = "transfer_failed"
    NOT_READY = "not_ready"
    DOCKER_CONFIRMATION_REQUIRED = "docker_confirmation_required"
    DOCKER_UNAVAILABLE = "docker_unavailable"
    DOCKER_INCOMPATIBLE = "docker_incompatible"
    DOCKER_INSTALL_FAILED = "docker_install_failed"
    CONFIGURATION_CONFLICT = "configuration_conflict"
    COMPOSE_INVALID = "compose_invalid"
    SERVICE_START_FAILED = "service_start_failed"
    ADMIN_BOOTSTRAP_FAILED = "admin_bootstrap_failed"
    ADMIN_RECOVERY_REQUIRED = "admin_recovery_required"
    INVALID_ADMIN_INPUT = "invalid_admin_input"
    INSTALLATION_MISMATCH = "installation_mismatch"
    VERSION_UNSUPPORTED = "version_unsupported"
    DOWNGRADE_BLOCKED = "downgrade_blocked"
    UPDATE_BUSY = "update_busy"
    UPDATE_BUILD_FAILED = "update_build_failed"
    UPDATE_MIGRATION_FAILED = "update_migration_failed"


class InvalidDeploymentTransition(ValueError):
    pass


STEPS = tuple(DeploymentStep)
INSTALLATION_STEPS = STEPS[STEPS.index(DeploymentStep.PREPARE_DOCKER):]


class DeploymentState(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    plan: DeploymentPlan
    id: UUID = Field(default_factory=uuid4)
    status: DeploymentStatus = DeploymentStatus.PENDING
    step: DeploymentStep | None = None
    failure: FailureCode | None = None
    diagnostics: ServerDiagnostics | None = None
    docker: DockerRuntime | None = None
    configuration: ConfigurationStatus | None = None
    release: Release | None = None
    services: StartedServices | None = None
    admin: AdminBootstrapStatus | None = None

    @model_validator(mode="after")
    def check_state(self) -> Self:
        if (self.status == DeploymentStatus.FAILED) != (self.failure is not None):
            raise ValueError("Only failed deployments require a failure code")
        if self.status == DeploymentStatus.PENDING and self.step is not None:
            raise ValueError("A pending deployment cannot have an active step")
        if self.status not in {DeploymentStatus.PENDING, DeploymentStatus.CANCELLED} and self.step is None:
            raise ValueError("Deployment step required")
        if self.status == DeploymentStatus.UP_TO_DATE:
            if (
                not self.plan.update_existing or self.step != DeploymentStep.DIAGNOSTICS or not self.diagnostics
                or not self.diagnostics.installed or not self.diagnostics.same_version
            ):
                raise ValueError("An unchanged release requires matching versions")
        if self.status == DeploymentStatus.AWAITING_CONFIRMATION and self.step != DeploymentStep.DIAGNOSTICS:
            raise ValueError("Confirmation follows diagnostics")
        reviewed = self.status == DeploymentStatus.AWAITING_CONFIRMATION or self.step in INSTALLATION_STEPS
        if self.diagnostics is not None:
            if self.diagnostics.plan != self.plan or self.step in (None, DeploymentStep.CONNECT):
                raise ValueError("Diagnostics must match the active deployment")
            if self.diagnostics.blockers and self.status != DeploymentStatus.FAILED:
                raise ValueError("Blocking issues prevent installation")
        if reviewed and (self.diagnostics is None or self.diagnostics.blockers):
            raise ValueError("A successful server check is required")
        if reviewed and self.diagnostics.same_version:
            raise ValueError("Cannot redeploy the current version")
        if reviewed and self.plan.update_existing != (self.diagnostics.installed is not None):
            raise ValueError("An update requires a verified installation")
        if self.plan.update_existing:
            if self.configuration == ConfigurationStatus.CREATED or self.admin == AdminBootstrapStatus.CREATED:
                raise ValueError("Updates must reuse the existing configuration and administrator")
            if self.status == DeploymentStatus.AWAITING_ADMIN:
                raise ValueError("Cannot create users during an update")
        if self.step in INSTALLATION_STEPS[1:]:
            if self.docker is None or self.docker.plan != self.plan:
                raise ValueError("A verified Docker runtime for this plan is required")
        elif self.docker is not None:
            raise ValueError("Unexpected Docker runtime before configuration")
        if (self.step in INSTALLATION_STEPS[2:]) != (self.configuration is not None):
            raise ValueError("A prepared configuration is required from the upload step onwards")
        if self.step in STEPS[STEPS.index(DeploymentStep.START_SERVICES):]:
            if self.release is None or self.release.version != self.plan.version:
                raise ValueError("An uploaded release matching the requested version is required")
        elif self.release is not None:
            raise ValueError("Unexpected release before upload")
        if (self.step in (DeploymentStep.BOOTSTRAP, DeploymentStep.VERIFY)) != (self.services is not None):
            raise ValueError("Service readiness must be established before bootstrap")
        if self.status == DeploymentStatus.AWAITING_ADMIN and self.step != DeploymentStep.BOOTSTRAP:
            raise ValueError("Administrator input requires the bootstrap step")
        if self.step == DeploymentStep.VERIFY:
            if self.admin not in (AdminBootstrapStatus.CREATED, AdminBootstrapStatus.EXISTING):
                raise ValueError("An active administrator is required before verification")
        elif self.admin is not None:
            raise ValueError("Unexpected administrator result before verification")
        if self.status == DeploymentStatus.SUCCEEDED and self.step != DeploymentStep.VERIFY:
            raise ValueError("Deployment must pass verification")
        return self

    def _transition(
        self, status: DeploymentStatus, step: DeploymentStep | None, failure: FailureCode | None = None,
    ) -> Self:
        return type(self)(
            id=self.id, plan=self.plan, status=status, step=step, failure=failure,
            diagnostics=self.diagnostics, docker=self.docker, configuration=self.configuration,
            release=self.release, services=self.services, admin=self.admin,
        )

    def _require(self, *allowed: DeploymentStatus) -> None:
        if self.status not in allowed:
            raise InvalidDeploymentTransition(f"Invalid operation for deployment in state {self.status.value}")

    def start(self) -> Self:
        self._require(DeploymentStatus.PENDING)
        return self._transition(DeploymentStatus.RUNNING, DeploymentStep.CONNECT)

    def complete_step(self, step: DeploymentStep) -> Self:
        self._require(DeploymentStatus.RUNNING)
        if step != self.step:
            raise InvalidDeploymentTransition("Only the active step can be completed")
        if step == DeploymentStep.DIAGNOSTICS:
            raise InvalidDeploymentTransition("Use complete_diagnostics with a server report")
        if step == DeploymentStep.PREPARE_DOCKER:
            raise InvalidDeploymentTransition("Use complete_docker with a verified runtime")
        if step == DeploymentStep.CONFIGURE:
            raise InvalidDeploymentTransition("Use complete_configuration with a configuration status")
        if step == DeploymentStep.UPLOAD:
            raise InvalidDeploymentTransition("Use complete_upload with a verified release")
        if step == DeploymentStep.START_SERVICES:
            raise InvalidDeploymentTransition("Use complete_start with a service readiness report")
        if step == DeploymentStep.BOOTSTRAP:
            raise InvalidDeploymentTransition("Use complete_bootstrap with an administrator result")
        if step == DeploymentStep.VERIFY:
            return self._transition(DeploymentStatus.SUCCEEDED, step)
        return self._transition(DeploymentStatus.RUNNING, STEPS[STEPS.index(step) + 1])

    def complete_diagnostics(self, report: ServerDiagnostics) -> Self:
        self._require(DeploymentStatus.RUNNING)
        if self.step != DeploymentStep.DIAGNOSTICS or report.plan != self.plan:
            raise InvalidDeploymentTransition("Diagnostics do not match the current step or plan")
        failure = None
        if report.blockers:
            issue = report.blockers[0]
            if issue in (DiagnosticIssue.UNSUPPORTED_OS, DiagnosticIssue.UNSUPPORTED_ARCHITECTURE):
                failure = FailureCode.UNSUPPORTED_SERVER
            elif issue in (DiagnosticIssue.INSTALL_NOT_WRITABLE, DiagnosticIssue.LOGS_NOT_READABLE):
                failure = FailureCode.PERMISSION_DENIED
            else:
                failure = FailureCode.NOT_READY
        status = DeploymentStatus.AWAITING_CONFIRMATION
        if failure:
            status = DeploymentStatus.FAILED
        elif report.same_version:
            status = DeploymentStatus.UP_TO_DATE
        return type(self)(
            id=self.id, plan=self.plan, step=self.step, diagnostics=report, failure=failure, status=status,
        )

    def confirm(self) -> Self:
        self._require(DeploymentStatus.AWAITING_CONFIRMATION)
        return self._transition(DeploymentStatus.RUNNING, DeploymentStep.PREPARE_DOCKER)

    def complete_docker(self, runtime: DockerRuntime) -> Self:
        self._require(DeploymentStatus.RUNNING)
        if self.step != DeploymentStep.PREPARE_DOCKER or runtime.plan != self.plan:
            raise InvalidDeploymentTransition("Docker runtime does not match the current step or plan")
        return type(self)(
            id=self.id, plan=self.plan, status=self.status, step=DeploymentStep.CONFIGURE,
            diagnostics=self.diagnostics, docker=runtime,
        )

    def complete_configuration(self, result: ConfigurationStatus) -> Self:
        self._require(DeploymentStatus.RUNNING)
        if self.step != DeploymentStep.CONFIGURE:
            raise InvalidDeploymentTransition("Configuration requires a verified Docker runtime")
        return type(self)(
            id=self.id, plan=self.plan, status=self.status, step=DeploymentStep.UPLOAD,
            diagnostics=self.diagnostics, docker=self.docker, configuration=result,
        )

    def complete_upload(self, release: Release) -> Self:
        self._require(DeploymentStatus.RUNNING)
        if self.step != DeploymentStep.UPLOAD or release.version != self.plan.version:
            raise InvalidDeploymentTransition("Release does not match the current step or version")
        return type(self)(
            id=self.id, plan=self.plan, status=self.status, step=DeploymentStep.START_SERVICES,
            diagnostics=self.diagnostics, docker=self.docker, configuration=self.configuration, release=release,
        )

    def complete_start(self, services: StartedServices) -> Self:
        self._require(DeploymentStatus.RUNNING)
        if self.step != DeploymentStep.START_SERVICES:
            raise InvalidDeploymentTransition("Only the service startup step accepts a readiness report")
        return type(self)(
            id=self.id, plan=self.plan, status=self.status, step=DeploymentStep.BOOTSTRAP,
            diagnostics=self.diagnostics, docker=self.docker, configuration=self.configuration,
            release=self.release, services=services,
        )

    def await_admin(self) -> Self:
        self._require(DeploymentStatus.RUNNING)
        if self.step != DeploymentStep.BOOTSTRAP:
            raise InvalidDeploymentTransition("Administrator input requires the bootstrap step")
        return self._transition(DeploymentStatus.AWAITING_ADMIN, self.step)

    def resume_bootstrap(self) -> Self:
        self._require(DeploymentStatus.AWAITING_ADMIN)
        return self._transition(DeploymentStatus.RUNNING, DeploymentStep.BOOTSTRAP)

    def complete_bootstrap(self, status: AdminBootstrapStatus) -> Self:
        self._require(DeploymentStatus.RUNNING)
        if self.step != DeploymentStep.BOOTSTRAP or status not in (
            AdminBootstrapStatus.CREATED, AdminBootstrapStatus.EXISTING,
        ):
            raise InvalidDeploymentTransition("An active administrator is required to complete bootstrap")
        return type(self)(
            id=self.id, plan=self.plan, status=self.status, step=DeploymentStep.VERIFY,
            diagnostics=self.diagnostics, docker=self.docker, configuration=self.configuration,
            release=self.release, services=self.services, admin=status,
        )

    def fail(self, code: FailureCode) -> Self:
        self._require(DeploymentStatus.RUNNING)
        return self._transition(DeploymentStatus.FAILED, self.step, code)

    def cancel(self) -> Self:
        self._require(
            DeploymentStatus.PENDING, DeploymentStatus.RUNNING, DeploymentStatus.AWAITING_CONFIRMATION,
            DeploymentStatus.AWAITING_ADMIN,
        )
        return self._transition(DeploymentStatus.CANCELLED, self.step)
