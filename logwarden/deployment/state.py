from enum import StrEnum
from typing import Self
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from logwarden.deployment.schemas import DeploymentPlan


class DeploymentStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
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


class FailureCode(StrEnum):
    CONNECTION = "connection"
    HOST_KEY = "host_key"
    HOST_KEY_CHANGED = "host_key_changed"
    CREDENTIAL_STORE = "credential_store"
    AUTHENTICATION = "authentication"
    TIMEOUT = "timeout"
    UNSUPPORTED_SERVER = "unsupported_server"
    PERMISSION_DENIED = "permission_denied"
    COMMAND_FAILED = "command_failed"
    TRANSFER_FAILED = "transfer_failed"
    NOT_READY = "not_ready"


class InvalidDeploymentTransition(ValueError):
    pass


STEPS = tuple(DeploymentStep)


class DeploymentState(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    plan: DeploymentPlan
    id: UUID = Field(default_factory=uuid4)
    status: DeploymentStatus = DeploymentStatus.PENDING
    step: DeploymentStep | None = None
    failure: FailureCode | None = None

    @model_validator(mode="after")
    def check_state(self) -> Self:
        if (self.status == DeploymentStatus.FAILED) != (self.failure is not None):
            raise ValueError("Only failed deployments require a failure code")
        if self.status == DeploymentStatus.PENDING and self.step is not None:
            raise ValueError("A pending deployment cannot have an active step")
        if self.status not in {DeploymentStatus.PENDING, DeploymentStatus.CANCELLED} and self.step is None:
            raise ValueError("Deployment step required")
        if self.status == DeploymentStatus.AWAITING_CONFIRMATION and self.step != DeploymentStep.DIAGNOSTICS:
            raise ValueError("Confirmation follows diagnostics")
        if self.status == DeploymentStatus.SUCCEEDED and self.step != DeploymentStep.VERIFY:
            raise ValueError("Deployment must pass verification")
        return self

    def _transition(
        self, status: DeploymentStatus, step: DeploymentStep | None, failure: FailureCode | None = None,
    ) -> Self:
        return type(self)(id=self.id, plan=self.plan, status=status, step=step, failure=failure)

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
            return self._transition(DeploymentStatus.AWAITING_CONFIRMATION, step)
        if step == DeploymentStep.VERIFY:
            return self._transition(DeploymentStatus.SUCCEEDED, step)
        return self._transition(DeploymentStatus.RUNNING, STEPS[STEPS.index(step) + 1])

    def confirm(self) -> Self:
        self._require(DeploymentStatus.AWAITING_CONFIRMATION)
        return self._transition(DeploymentStatus.RUNNING, DeploymentStep.PREPARE_DOCKER)

    def fail(self, code: FailureCode) -> Self:
        self._require(DeploymentStatus.RUNNING)
        return self._transition(DeploymentStatus.FAILED, self.step, code)

    def cancel(self) -> Self:
        self._require(DeploymentStatus.PENDING, DeploymentStatus.RUNNING, DeploymentStatus.AWAITING_CONFIRMATION)
        return self._transition(DeploymentStatus.CANCELLED, self.step)
