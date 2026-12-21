from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum

from logwarden.deployment.diagnostics import SUPPORTED_RELEASES, ServerDiagnostics
from logwarden.deployment.docker_runtime import SUDO
from logwarden.deployment.schemas import DeploymentPlan

ENGINE_PACKAGES = ("docker-ce", "docker-ce-cli", "containerd.io", "docker-buildx-plugin", "docker-compose-plugin")


class DockerAction(StrEnum):
    INSTALL_ENGINE = "install_engine"
    INSTALL_COMPOSE = "install_compose"
    USE_SUDO = "use_sudo"


@dataclass(frozen=True, slots=True)
class DockerRequest:
    plan: DeploymentPlan
    action: DockerAction
    packages: tuple[str, ...]
    use_sudo: bool
    configure_repository: bool = False

    @property
    def prerequisites(self) -> tuple[str, ...]:
        return ("ca-certificates", "curl") if self.configure_repository else ()


ConfirmDocker = Callable[[DockerRequest], Awaitable[bool]]


APT_SETUP = """
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
export DEBIAN_FRONTEND=noninteractive
update() {
    apt-get -o APT::Update::Error-Mode=any update
}
install_packages() {
    apt-get -y --no-remove --no-upgrade install "$@"
}
update
""".strip()

ADD_REPOSITORY = """
distribution=$1
suite=$2
shift 2
if ! grep -qsE "^[^#]*https://download[.]docker[.]com/linux/$distribution(/|[[:space:]]|$)" /etc/apt/sources.list /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources; then
    install_packages ca-certificates curl
    mkdir -p /etc/apt/keyrings
    work=$(mktemp -d /etc/apt/logwarden.XXXXXXXX)
    trap 'rm -f "$work/key" "$work/source"; rmdir "$work"' EXIT
    curl -fsS --proto '=https' --max-time 60 "https://download.docker.com/linux/$distribution/gpg" -o "$work/key"
    test -s "$work/key"
    key=/etc/apt/keyrings/logwarden-docker.asc
    source=/etc/apt/sources.list.d/logwarden-docker.list
    arch=$(dpkg --print-architecture)
    printf 'deb [arch=%s signed-by=%s] https://download.docker.com/linux/%s %s stable\\n' "$arch" "$key" "$distribution" "$suite" > "$work/source"
    chmod 0644 "$work/key" "$work/source"
    ln -T "$work/key" "$key" || cmp -s "$work/key" "$key"
    ln -T "$work/source" "$source"
    update
fi
""".strip()


def installation_command(request: DockerRequest, diagnostics: ServerDiagnostics) -> tuple[str, ...]:
    prefix = SUDO if request.use_sudo else ()
    commands = [APT_SETUP]
    args = []
    if request.configure_repository:
        distribution = diagnostics.distribution
        args.extend((distribution, SUPPORTED_RELEASES[distribution][diagnostics.version]))
        commands.append(ADD_REPOSITORY)
    commands.append('install_packages "$@"')
    if request.action == DockerAction.INSTALL_ENGINE:
        commands.append("systemctl start docker")
    return (*prefix, "/bin/sh", "-eu", "-c", "\n".join(commands), "logwarden", *args, *request.packages)
