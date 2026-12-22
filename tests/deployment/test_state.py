import pytest
from pydantic import ValidationError

from logwarden.deployment.bundle import Release
from logwarden.deployment.diagnostics import ServerDiagnostics
from logwarden.deployment.docker_runtime import DockerRuntime
from logwarden.deployment.schemas import DeploymentPlan, ServerTarget
from logwarden.deployment.services import StartedServices
from logwarden.users.enums import AdminBootstrapStatus
from logwarden.deployment.state import (
    ConfigurationStatus,
    DeploymentState,
    DeploymentStatus,
    DeploymentStep,
    FailureCode,
    InvalidDeploymentTransition,
)


@pytest.fixture
def pending():
    target = ServerTarget(host="example.test", username="operator")
    return DeploymentState(plan=DeploymentPlan(server=target, version="v0.1.0"))


def awaiting_confirmation(pending):
    connected = pending.start().complete_step(DeploymentStep.CONNECT)
    report = ServerDiagnostics(
        plan=pending.plan, distribution="ubuntu", version="24.04", architecture="x86_64",
        memory_bytes=4 * 1024**3, memory_available_bytes=1024**3, disk_free_bytes=12 * 1024**3, uid=1000,
        install_dir=pending.plan.install_dir, install_writable=True, busy_ports=(),
    )
    return connected.complete_diagnostics(report)


def test_installation_requires_confirmation_and_verification(pending):
    review = awaiting_confirmation(pending)
    assert pending.status == DeploymentStatus.PENDING and pending.step is None
    assert review.status == DeploymentStatus.AWAITING_CONFIRMATION
    with pytest.raises(InvalidDeploymentTransition):
        review.complete_step(DeploymentStep.DIAGNOSTICS)
    state = review.confirm()
    with pytest.raises(InvalidDeploymentTransition):
        state.complete_step(DeploymentStep.PREPARE_DOCKER)
    runtime = DockerRuntime(
        plan=state.plan, client_version="28.0.0", engine_version="28.0.0", compose_version="2.20.0", use_sudo=False,
    )
    state = state.complete_docker(runtime)
    with pytest.raises(InvalidDeploymentTransition):
        state.complete_step(DeploymentStep.CONFIGURE)
    state = state.complete_configuration(ConfigurationStatus.CREATED)
    with pytest.raises(InvalidDeploymentTransition):
        state.complete_step(DeploymentStep.UPLOAD)
    release = Release(version=state.plan.version, sha256="d" * 64, file_count=250, size_bytes=1000)
    state = state.complete_upload(release)
    with pytest.raises(InvalidDeploymentTransition):
        state.complete_step(DeploymentStep.START_SERVICES)
    services = StartedServices(healthy=("api", "beat", "postgres", "redis", "worker"), migration_exit_code=0)
    state = state.complete_start(services)
    with pytest.raises(InvalidDeploymentTransition):
        state.complete_step(DeploymentStep.BOOTSTRAP)
    state = state.complete_bootstrap(AdminBootstrapStatus.CREATED)
    assert state.status == DeploymentStatus.RUNNING and state.step == DeploymentStep.VERIFY
    state = state.complete_step(DeploymentStep.VERIFY)
    assert state.admin == AdminBootstrapStatus.CREATED
    assert state.status == DeploymentStatus.SUCCEEDED
    assert state.id == pending.id and state.plan == pending.plan
    assert DeploymentState.model_validate_json(state.model_dump_json()) == state
    with pytest.raises(InvalidDeploymentTransition):
        state.cancel()


def test_reject_duplicate_and_out_of_order_steps(pending):
    connecting = pending.start()
    inspecting = connecting.complete_step(DeploymentStep.CONNECT)
    with pytest.raises(InvalidDeploymentTransition):
        connecting.start()
    with pytest.raises(InvalidDeploymentTransition):
        inspecting.complete_step(DeploymentStep.CONNECT)
    with pytest.raises(InvalidDeploymentTransition):
        inspecting.complete_step(DeploymentStep.PREPARE_DOCKER)
    with pytest.raises(InvalidDeploymentTransition):
        inspecting.complete_step(DeploymentStep.DIAGNOSTICS)
    with pytest.raises(InvalidDeploymentTransition):
        inspecting.confirm()
    with pytest.raises(InvalidDeploymentTransition):
        awaiting_confirmation(pending).confirm().confirm()


def test_failure_preserves_step_and_only_accepts_known_error_codes(pending):
    running = awaiting_confirmation(pending).confirm()
    failed = running.fail(FailureCode.PERMISSION_DENIED)
    assert failed.status == DeploymentStatus.FAILED
    assert failed.failure == FailureCode.PERMISSION_DENIED and failed.step == DeploymentStep.PREPARE_DOCKER
    with pytest.raises(InvalidDeploymentTransition):
        failed.complete_step(DeploymentStep.PREPARE_DOCKER)
    with pytest.raises(InvalidDeploymentTransition):
        failed.start()
    with pytest.raises(ValidationError) as error:
        running.fail("private-command-output")
    assert "private-command-output" not in str(error.value)


def test_cancel_before_or_during_installation(pending):
    review = awaiting_confirmation(pending)
    for state in (pending, pending.start(), review, review.confirm()):
        cancelled = state.cancel()
        assert cancelled.status == DeploymentStatus.CANCELLED
        assert cancelled.step == state.step and cancelled.failure is None
        with pytest.raises(InvalidDeploymentTransition):
            cancelled.confirm()
        with pytest.raises(InvalidDeploymentTransition):
            cancelled.start()


@pytest.mark.parametrize("changes", [
    {"status": "succeeded", "step": "upload"},
    {"status": "awaiting_confirmation", "step": "diagnostics"},
    {"status": "running", "step": "prepare_docker"},
    {"status": "running"},
    {"status": "pending", "step": "connect"},
    {"status": "awaiting_confirmation", "step": "start_services"},
    {"status": "failed", "step": "configure"},
    {"status": "succeeded", "step": "verify", "failure": "timeout"},
])
def test_reject_inconsistent_serialized_state(pending, changes):
    with pytest.raises(ValidationError):
        DeploymentState.model_validate(pending.model_dump() | changes)
