from logwarden.deployment.diagnostics import DiagnosticIssue, ServerDiagnostics
from logwarden.deployment.docker_install import DockerAction, DockerRequest
from logwarden.deployment.state import STEPS, DeploymentState, DeploymentStatus, DeploymentStep, FailureCode
from logwarden.users.enums import AdminBootstrapStatus

STAGES = {
    DeploymentStep.CONNECT: "SSH connection",
    DeploymentStep.DIAGNOSTICS: "Server check",
    DeploymentStep.PREPARE_DOCKER: "Docker setup",
    DeploymentStep.CONFIGURE: "Environment setup",
    DeploymentStep.UPLOAD: "File transfer",
    DeploymentStep.START_SERVICES: "Service startup",
    DeploymentStep.BOOTSTRAP: "Administrator",
    DeploymentStep.VERIFY: "API check",
}

ACTIVITY = {
    DeploymentStep.CONNECT: "Verifying the server key and connecting over SSH.",
    DeploymentStep.DIAGNOSTICS: "Checking the operating system, directory access, resources, and available ports.",
    DeploymentStep.PREPARE_DOCKER: "Building the archive and checking Docker Engine and Compose.",
    DeploymentStep.CONFIGURE: "Checking the installation directory and server settings.",
    DeploymentStep.UPLOAD: "Uploading the archive over SFTP and verifying its checksum.",
    DeploymentStep.START_SERVICES: "Building images, running migrations, and waiting for containers to become ready.",
    DeploymentStep.BOOTSTRAP: "Checking for an active administrator.",
    DeploymentStep.VERIFY: "Checking /health and /ready through the SSH tunnel.",
}

ERRORS = {
    FailureCode.CONNECTION: "SSH connection failed. Check the server address, port, and network connection.",
    FailureCode.TUNNEL_FAILED: "Could not open the tunnel. Check API availability and SSH port forwarding permissions.",
    FailureCode.HOST_KEY: "Could not verify the server key. Check its fingerprint and ~/.ssh/known_hosts.",
    FailureCode.HOST_KEY_CHANGED: "The server key has changed. Verify the new fingerprint with your administrator.",
    FailureCode.CREDENTIAL_STORE: "Unlock the system credential store and try again.",
    FailureCode.AUTHENTICATION: "Check the SSH username, private key, and passphrase.",
    FailureCode.TIMEOUT: "The operation timed out. Check the connection and processes on the server.",
    FailureCode.UNSUPPORTED_SERVER: "Check the Linux version and CPU architecture.",
    FailureCode.PERMISSION_DENIED: "Check the SSH user's directory access and permission to run the required commands.",
    FailureCode.COMMAND_FAILED: "A server command failed. Check system utilities and permissions.",
    FailureCode.BUNDLE_INVALID: "Could not build the archive. Check the local source files and project version.",
    FailureCode.CHECKSUM_MISMATCH: "Checksums do not match. Check the source files and retry the transfer.",
    FailureCode.RELEASE_CONFLICT: "Release files differ from the expected files. Check the releases directory on the server.",
    FailureCode.TRANSFER_FAILED: "File transfer failed. Check SFTP and available disk space.",
    FailureCode.NOT_READY: "The API is not ready. Check the containers, database, and API port.",
    FailureCode.DOCKER_CONFIRMATION_REQUIRED: "Confirm changes to Docker settings.",
    FailureCode.DOCKER_UNAVAILABLE: "Check that Docker Engine is running and its socket is accessible.",
    FailureCode.DOCKER_INCOMPATIBLE: "Check Docker CLI, Engine, and Compose versions and package compatibility.",
    FailureCode.DOCKER_INSTALL_FAILED: "Check access to the Docker repository and the state of APT packages.",
    FailureCode.CONFIGURATION_CONFLICT: "Server settings differ from the plan. Check .env and the selected ports.",
    FailureCode.COMPOSE_INVALID: "Check the Docker Compose configuration of the installed release.",
    FailureCode.SERVICE_START_FAILED: "Check the container logs and migration results.",
    FailureCode.ADMIN_BOOTSTRAP_FAILED: "Check database availability and the status of the first account.",
    FailureCode.ADMIN_RECOVERY_REQUIRED: "No active administrator. Run create-admin on the server to restore access.",
    FailureCode.INSTALLATION_MISMATCH: "Could not verify the installation. Check the directory, ports, and project containers.",
    FailureCode.VERSION_UNSUPPORTED: "Use a three-part version number such as 1.2.0.",
    FailureCode.DOWNGRADE_BLOCKED: "The server is running a newer version. Downgrades are blocked.",
    FailureCode.UPDATE_BUSY: "An operation is already running in this directory. Wait for it to finish.",
    FailureCode.UPDATE_BUILD_FAILED: "Image build failed. Running services were left online.",
    FailureCode.UPDATE_MIGRATION_FAILED: "Migrations failed. The application is stopped. Check the migrations log and database before recovery.",
    FailureCode.INVALID_ADMIN_INPUT: "Check the first administrator's username and password.",
}

ISSUES = {
    DiagnosticIssue.UNSUPPORTED_OS: "A supported version of Ubuntu or Debian is required.",
    DiagnosticIssue.UNSUPPORTED_ARCHITECTURE: "An x86_64 or aarch64 CPU is required.",
    DiagnosticIssue.INSTALL_NOT_WRITABLE: "Choose a writable installation directory.",
    DiagnosticIssue.LOGS_NOT_READABLE: "Check read permissions for the log directory.",
    DiagnosticIssue.UNSAFE_PATH: "Check the installation and log directory paths.",
    DiagnosticIssue.PORT_IN_USE: "Free the following ports",
    DiagnosticIssue.DISK_FULL: "No disk space available.",
    DiagnosticIssue.LOW_MEMORY: "Memory is below the recommended minimum.",
    DiagnosticIssue.LOW_DISK: "Free disk space is below the recommended minimum.",
}

CANCEL_NOTE = "Changes on the server will remain. Commands already started may continue running."


def completed_steps(state: DeploymentState) -> int:
    if state.status == DeploymentStatus.SUCCEEDED:
        return len(STEPS)
    return STEPS.index(state.step) if state.step else 0


def diagnostics_text(report: ServerDiagnostics) -> str:
    lines = [
        f"{report.distribution} {report.version} · {report.architecture}",
        f"Memory {report.memory_bytes / 1024**3:.1f} GiB · Free disk space {report.disk_free_bytes / 1024**3:.1f} GiB",
    ]
    for issue in (*report.blockers, *report.warnings):
        text = ISSUES[issue]
        if issue == DiagnosticIssue.PORT_IN_USE:
            text += " " + ", ".join(map(str, report.busy_ports)) + "."
        lines.append(text)
    if report.installed:
        lines[:0] = [
            f"LogWarden {report.installed.version} → {report.plan.version}",
            f"Directory · {report.install_dir}",
            "The API and workers will stop during migrations. Create a database backup first.",
            "There is no automatic rollback. PostgreSQL and Redis will continue running.",
        ]
    elif not report.blockers:
        lines.extend((
            f"Install LogWarden {report.plan.version} in {report.install_dir}?",
            "LogWarden will configure the server, upload the files, start the containers, and run migrations.",
            "Cancelling does not undo changes on the server.",
        ))
    return "\n".join(lines)


def describe(state: DeploymentState) -> str:
    if state.status == DeploymentStatus.UP_TO_DATE:
        return f"Version {state.plan.version} is already installed. No changes were made."
    if state.status == DeploymentStatus.FAILED:
        if state.diagnostics and state.diagnostics.blockers:
            return diagnostics_text(state.diagnostics)
        if state.failure == FailureCode.NOT_READY and state.step == DeploymentStep.START_SERVICES:
            return "Check container status and the migration exit code in Docker Compose."
        return ERRORS[state.failure]
    if state.status == DeploymentStatus.CANCELLED:
        return CANCEL_NOTE if state.step in STEPS[2:] else "Operation cancelled before any server changes."
    if state.status == DeploymentStatus.SUCCEEDED:
        if state.plan.update_existing:
            return (
                f"Version {state.diagnostics.installed.version} → {state.release.version}. "
                "Migrations complete. Services are ready and the API was verified over SSH."
            )
        admin = "First administrator created." if state.admin == AdminBootstrapStatus.CREATED else "An administrator already exists."
        return f"{admin}\nServices are running. The API and database connection were verified over SSH.\nThe test tunnel is closed."
    if state.status == DeploymentStatus.AWAITING_CONFIRMATION:
        return diagnostics_text(state.diagnostics)
    if state.status == DeploymentStatus.AWAITING_ADMIN:
        return "Enter the first administrator's credentials to continue."
    if state.plan.update_existing and state.step:
        return {
            DeploymentStep.DIAGNOSTICS: "Checking the installation and reading the version from the running container.",
            DeploymentStep.CONFIGURE: "Checking the current configuration without changing .env.",
            DeploymentStep.START_SERVICES: "Building images, running migrations, and restarting the API and workers.",
            DeploymentStep.BOOTSTRAP: "Checking for an active administrator.",
        }.get(state.step, ACTIVITY[state.step])
    return ACTIVITY[state.step] if state.step else "Preparing to connect."


def docker_text(request: DockerRequest) -> str:
    lines = [{
        DockerAction.INSTALL_ENGINE: "Install Docker Engine and start the service?",
        DockerAction.INSTALL_COMPOSE: "Install Docker Compose?",
        DockerAction.USE_SUDO: "Allow Docker commands to run with sudo?",
    }[request.action]]
    if request.configure_repository:
        lines.append("The Docker repository will be added if needed.")
    if request.packages:
        lines.append("Packages · " + ", ".join((*request.prerequisites, *request.packages)))
        if request.use_sudo:
            lines.append("Installation requires sudo.")
    return "\n".join(lines)
