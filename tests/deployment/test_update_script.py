import hashlib
import subprocess
import sys

import pytest

from logwarden.deployment.updates import UPDATE


@pytest.mark.skipif(sys.platform != "linux", reason="Requires Linux flock and shell")
def test_linux_update_lock_and_command_order(tmp_path):
    root = tmp_path / "server path"
    root.mkdir()
    project = "logwarden-" + "a" * 16
    environment = root / ".env"
    value = f"COMPOSE_PROJECT_NAME={project}\n"
    environment.write_text(value)
    digest = hashlib.sha256(value.encode()).hexdigest()
    commands = root / "commands"
    docker = """
        action=$1
        shift
        if [ "$1" = container ]; then
            echo ids
            exit 0
        fi
        [ "$1" = compose ] && [ "$3" = "logwarden-aaaaaaaaaaaaaaaa" ] || exit 1
        shift 9
        echo "$1" >>commands
        if [ "$1" = build ] && [ "$action" = drift ]; then
            echo changed >>.env
        fi
        [ "$1" != "$action" ]
    """

    def run(action="ok", ids="ids", locked=False):
        commands.write_text("")
        args = (
            "flock", "-n", "-E", "75", str(root), "/bin/sh", "-eu", "-c", UPDATE,
            "logwarden", str(root), project, str(root / "release v2"), ids, digest,
            "/bin/sh", "-c", docker, "mock", action,
        )
        if locked:
            args = ("flock", str(root), *args)
        result = subprocess.run(args, capture_output=True, timeout=5)
        return result.returncode, commands.read_text().splitlines()

    assert run(locked=True) == (75, [])
    assert run(ids="old") == (20, [])
    assert run("build") == (22, ["build"])
    assert run("stop") == (23, ["build", "stop"])
    assert run("up") == (24, ["build", "stop", "up"])
    assert run() == (0, ["build", "stop", "up", "up"])
    assert environment.read_text() == value
    assert run("drift") == (21, ["build"])
