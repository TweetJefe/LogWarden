from logwarden.deployment.diagnostics import ServerDiagnostics
from logwarden.deployment.docker_runtime import DockerRuntime
from logwarden.deployment.schemas import DeploymentPlan, ServerTarget
from logwarden.deployment.state import DeploymentState, DeploymentStep


def configuring(*, version="v1", **options):
    plan = DeploymentPlan(server=ServerTarget(host="node", username="operator"), version=version, **options)
    report = ServerDiagnostics(
        plan=plan, distribution="debian", version="12", architecture="x86_64", memory_bytes=4 * 1024**3,
        memory_available_bytes=1024**3, disk_free_bytes=12 * 1024**3, uid=1000, install_dir=plan.install_dir,
        install_writable=True, log_source_root=plan.log_source_root,
        logs_readable=True if plan.log_source_root else None, busy_ports=(),
    )
    runtime = DockerRuntime(
        plan=plan, client_version="29.5.3", engine_version="29.5.3", compose_version="5.1.4", use_sudo=False,
    )
    state = DeploymentState(plan=plan).start().complete_step(DeploymentStep.CONNECT)
    return state.complete_diagnostics(report).confirm().complete_docker(runtime)
