import re

from pydantic import BaseModel, ConfigDict, Field, model_validator

from logwarden.deployment.schemas import DeploymentPlan

MINIMUM_CLIENT = (24, 0, 0)
MINIMUM_ENGINE = (28, 0, 0)
MINIMUM_COMPOSE = (2, 20, 0)
DOCKER_CLI = "/usr/bin/docker"
SUDO = ("/usr/bin/sudo", "-n", "-H", "--")
LOCAL_SOCKET = "/var/run/docker.sock"


def docker_command(use_sudo: bool) -> tuple[str, ...]:
    prefix = SUDO if use_sudo else ()
    return (*prefix, DOCKER_CLI, "--host", f"unix://{LOCAL_SOCKET}")


def version_numbers(value: str) -> tuple[int, int, int]:
    match = re.fullmatch(r"v?([0-9]{1,5})\.([0-9]{1,5})\.([0-9]{1,5})(?:[+~-][a-zA-Z0-9._+~-]{1,48})?", value)
    if not match or re.search(r"[-~](?:rc|beta|alpha|dev)", value, re.I):
        raise ValueError("Invalid Docker version")
    return int(match[1]), int(match[2]), int(match[3])


class DockerRuntime(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    plan: DeploymentPlan
    client_version: str
    engine_version: str
    compose_version: str
    use_sudo: bool = Field(strict=True)

    @model_validator(mode="after")
    def check_versions(self):
        if (
            version_numbers(self.client_version) < MINIMUM_CLIENT
            or version_numbers(self.engine_version) < MINIMUM_ENGINE
            or version_numbers(self.compose_version) < MINIMUM_COMPOSE
        ):
            raise ValueError("Unsupported Docker version")
        return self

    @property
    def command(self) -> tuple[str, ...]:
        return docker_command(self.use_sudo)
