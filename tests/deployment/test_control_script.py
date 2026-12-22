import subprocess
import sys

import pytest

from logwarden.deployment.inventory import INSPECT_PROJECT
from logwarden.deployment.service_control import CONTROL_SCRIPT


@pytest.mark.skipif(sys.platform != "linux", reason="Requires Linux shell")
def test_linux_service_control_order_and_migration_guard(tmp_path):
    commands = tmp_path / "commands"
    setup = r"""
action=$1
migration=$2
inventory=verified
expected_inventory=$3
set -- api postgres redis worker beat migrations
check_root() { :; }
docker() {
    case "$1/$2" in
        container/inspect)
            shift 4
            if [ "$#" = 1 ]; then
                echo "$migration"
            elif [ "$#" != 6 ]; then
                echo "health $*" >>commands
                for service in "$@"; do echo healthy; done
            fi ;;
        container/start|container/stop) echo "$*" >>commands ;;
        *) exit 99 ;;
    esac
}
"""
    assert CONTROL_SCRIPT.startswith(INSPECT_PROJECT + "\n")
    script = setup + CONTROL_SCRIPT.removeprefix(INSPECT_PROJECT)

    def run(action, migration="exited|none|0", inventory="verified", expected=0):
        commands.write_text("")
        result = subprocess.run(
            ("/bin/sh", "-eu", "-c", script, "test", action, "migrations|" + migration, inventory),
            cwd=tmp_path, timeout=5, capture_output=True,
        )
        assert result.returncode == expected, result.stderr
        return commands.read_text().splitlines()

    assert not run("status")
    assert not run("stop", inventory="changed", expected=20)
    assert not run("stop", migration="running|none|0", expected=55)
    assert not run("start", migration="exited|none|1", expected=52)
    assert run("stop") == ["container stop --timeout 60 beat api worker", "container stop --timeout 60 redis postgres"]
    assert run("start") == [
        "container start postgres redis", "health postgres redis",
        "container start api worker beat", "health api worker beat",
    ]
