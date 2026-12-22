import os
import re
import secrets
import shutil
import tomllib
from contextlib import asynccontextmanager
from pathlib import Path

from alembic.script import ScriptDirectory

from logwarden.deployment.bundle import SOURCE_ROOT, _sources
from logwarden.deployment.schemas import DeploymentPlan, ServerTarget
from logwarden.deployment.ssh import AsyncSSHConnector

VERSION = tomllib.loads((SOURCE_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
REVISION = "e2e_deployment_upgrade"
CLEANUP = r"""
root=$1
printf '%s\n' "$root" | grep -Eq '^/tmp/logwarden-e2e\.[a-zA-Z0-9]{12}$'
[ "$(realpath -e -- "$root")" = "$root" ]
[ "$(stat -c '%u:%a:%i' "$root")" = "$2" ]
cd -- "$root"
if [ -f .env ]; then
    [ ! -L .env ]
    project=$(sed -n '1s/^COMPOSE_PROJECT_NAME=//p' .env)
    printf '%s\n' "$project" | grep -Eq '^logwarden-[a-f0-9]{16}$'
    for file in releases/*/compose.yaml; do
        [ -f "$file" ] || break
        ids=$(docker ps -aq --filter "label=com.docker.compose.project=$project")
        for id in $ids; do
            path=$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' "$id")
            case "$path" in "$root/releases/"*) ;; *) exit 1 ;; esac
        done
        docker compose -p "$project" --env-file "$root/.env" -f "$file" down --volumes --rmi local
        break
    done
fi
cd /
find "$root" -xdev -depth -delete
""".strip()


def make_upgrade(destination: Path) -> str:
    major, minor, patch = VERSION.split(".")
    version = f"{major}.{minor}.{int(patch) + 1}"
    for name in _sources(SOURCE_ROOT):
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SOURCE_ROOT / name, target)
    for name in ("pyproject.toml", "uv.lock"):
        path = destination / name
        text = path.read_text(encoding="utf-8")
        package = f'name = "logwarden"\nversion = "{VERSION}"'
        assert text.count(package) == 1
        path.write_text(text.replace(package, f'name = "logwarden"\nversion = "{version}"'), encoding="utf-8")
    head = ScriptDirectory(str(destination / "migrations")).get_current_head()
    assert head
    migration = destination / "migrations" / "versions" / f"{REVISION}.py"
    migration.write_text(
        f'from alembic import op\n\nrevision = "{REVISION}"\ndown_revision = "{head}"\n\n'
        'def upgrade():\n    op.execute("CREATE TABLE deployment_probe (id integer PRIMARY KEY)")\n\n'
        'def downgrade():\n    op.drop_table("deployment_probe")\n',
        encoding="utf-8",
    )
    return version


def ssh_target():
    server = ServerTarget(
        host=os.environ["LOGWARDEN_E2E_SSH_HOST"],
        username=os.environ["LOGWARDEN_E2E_SSH_USER"],
        port=int(os.getenv("LOGWARDEN_E2E_SSH_PORT", "22")),
    )
    connector = AsyncSSHConnector(
        private_key=Path(os.environ["LOGWARDEN_E2E_SSH_KEY"]).expanduser(),
        known_hosts=Path(os.getenv("LOGWARDEN_E2E_KNOWN_HOSTS", "~/.ssh/known_hosts")).expanduser(),
    )
    return server, connector


@asynccontextmanager
async def temporary_installation(server, connector):
    async with connector.connect(server) as session:
        created = await session.execute((
            "sh", "-eu", "-c",
            'root=$(mktemp -d /tmp/logwarden-e2e.XXXXXXXXXXXX); '
            'mkdir -p "$root/data/log-sources" "$root/data/git-sources"; stat -c "%n %u:%a:%i" "$root"',
        ), timeout=15)
        assert created.exit_code == 0
        directory, identity = created.stdout.strip().split()
        assert re.fullmatch(r"/tmp/logwarden-e2e\.[a-zA-Z0-9]{12}", directory)
        assert re.fullmatch(r"\d+:700:\d+", identity)
    try:
        ports = secrets.SystemRandom().sample(range(20000, 32000), 4)
        ports = [port for port in ports if port != server.port]
        yield DeploymentPlan(
            server=server, version=VERSION, install_dir=directory,
            api_port=ports[0], postgres_port=ports[1], redis_port=ports[2],
        )
    finally:
        async with connector.connect(server) as session:
            result = await session.execute((
                "/usr/bin/env", "-i", "PATH=/usr/bin:/bin", "/usr/bin/flock", "-n", directory,
                "/bin/sh", "-eu", "-c", CLEANUP, "logwarden", directory, identity,
            ), timeout=180)
            assert result.exit_code == 0, f"Check deployment test cleanup in {directory}"
