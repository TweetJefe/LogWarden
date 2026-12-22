from enum import StrEnum
from pathlib import PurePosixPath

from pydantic import BaseModel, ConfigDict, Field, model_validator

from logwarden.deployment.schemas import DeploymentPlan, Port

SUPPORTED_RELEASES = {
    "ubuntu": {"22.04": "jammy", "24.04": "noble"},
    "debian": {"12": "bookworm", "13": "trixie"},
}
SUPPORTED_ARCHITECTURES = {"x86_64", "aarch64"}


def resolved_directory(path: str) -> bool:
    directory = PurePosixPath(path)
    return (
        path.isprintable() and directory.anchor == "/" and ".." not in directory.parts
        and str(directory) == path and "\\" not in path
    )


class DiagnosticIssue(StrEnum):
    UNSUPPORTED_OS = "unsupported_os"
    UNSUPPORTED_ARCHITECTURE = "unsupported_architecture"
    INSTALL_NOT_WRITABLE = "install_not_writable"
    LOGS_NOT_READABLE = "logs_not_readable"
    UNSAFE_PATH = "unsafe_path"
    PORT_IN_USE = "port_in_use"
    DISK_FULL = "disk_full"
    LOW_MEMORY = "low_memory"
    LOW_DISK = "low_disk"


class ResourceTargets(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    memory_bytes: int = Field(default=2 * 1024**3, gt=0)
    disk_bytes: int = Field(default=5 * 1024**3, gt=0)


class InstalledRelease(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    project: str = Field(pattern=r"^logwarden-[a-f0-9]{16}$")
    version: str = Field(pattern=r"^v?[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}$")
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    environment_digest: str = Field(pattern=r"^[a-f0-9]{64}$", repr=False)
    api_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    postgres_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    redis_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    use_sudo: bool = Field(strict=True)


class ServerDiagnostics(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    plan: DeploymentPlan
    distribution: str = Field(pattern=r"^[a-z0-9._-]{1,64}$")
    version: str = Field(pattern=r"^[a-zA-Z0-9._-]{1,64}$")
    architecture: str = Field(pattern=r"^[a-zA-Z0-9._-]{1,64}$")
    memory_bytes: int = Field(gt=0, strict=True)
    memory_available_bytes: int = Field(ge=0, strict=True)
    disk_free_bytes: int = Field(ge=0, strict=True)
    uid: int = Field(ge=0, strict=True)
    install_dir: str
    install_writable: bool = Field(strict=True)
    log_source_root: str | None = None
    logs_readable: bool | None = Field(default=None, strict=True)
    busy_ports: tuple[Port, ...]
    targets: ResourceTargets = ResourceTargets()
    installed: InstalledRelease | None = None

    @model_validator(mode="after")
    def check_results(self):
        if self.memory_available_bytes > self.memory_bytes:
            raise ValueError("Available memory exceeds total memory")
        if not set(self.busy_ports).issubset(self.plan.service_ports):
            raise ValueError("Unexpected port in diagnostics")
        configured = self.plan.log_source_root is not None
        if configured != (self.log_source_root is not None) or configured != (self.logs_readable is not None):
            raise ValueError("Log checks must match the selected source")
        for path in (self.install_dir, self.log_source_root):
            if path is not None and not resolved_directory(path):
                raise ValueError("Invalid resolved directory")
        return self

    @property
    def same_version(self) -> bool:
        return self.installed is not None and self.installed.version.removeprefix("v") == self.plan.version.removeprefix("v")

    @property
    def blockers(self) -> tuple[DiagnosticIssue, ...]:
        issues = []
        if self.version not in SUPPORTED_RELEASES.get(self.distribution, ()):
            issues.append(DiagnosticIssue.UNSUPPORTED_OS)
        if self.architecture not in SUPPORTED_ARCHITECTURES:
            issues.append(DiagnosticIssue.UNSUPPORTED_ARCHITECTURE)
        if not self.install_writable:
            issues.append(DiagnosticIssue.INSTALL_NOT_WRITABLE)
        if self.logs_readable is False:
            issues.append(DiagnosticIssue.LOGS_NOT_READABLE)
        if self.install_dir == "/" or (
            self.log_source_root and PurePosixPath(self.install_dir).is_relative_to(self.log_source_root)
        ):
            issues.append(DiagnosticIssue.UNSAFE_PATH)
        if self.busy_ports and not self.plan.update_existing:
            issues.append(DiagnosticIssue.PORT_IN_USE)
        if self.disk_free_bytes == 0:
            issues.append(DiagnosticIssue.DISK_FULL)
        return tuple(issues)

    @property
    def warnings(self) -> tuple[DiagnosticIssue, ...]:
        issues = []
        if self.memory_bytes < self.targets.memory_bytes:
            issues.append(DiagnosticIssue.LOW_MEMORY)
        if 0 < self.disk_free_bytes < self.targets.disk_bytes:
            issues.append(DiagnosticIssue.LOW_DISK)
        return tuple(issues)
