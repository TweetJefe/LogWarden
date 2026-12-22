import hashlib
import subprocess
import sys

import pytest

from logwarden.deployment.uninstall_script import UNINSTALL_SCRIPT


@pytest.mark.skipif(sys.platform != "linux", reason="Requires Linux permissions and shell")
def test_linux_uninstall_limits_scope_and_rechecks_inventory(tmp_path):
    root = tmp_path / "server path"
    root.mkdir(mode=0o700)
    project = "logwarden-" + "a" * 16
    env = root / ".env"
    env.write_text(f"COMPOSE_PROJECT_NAME={project}\n")
    env.chmod(0o600)
    digest = hashlib.sha256(env.read_bytes()).hexdigest()
    commands = root / "commands"
    backup = root / "backups" / "manual.dump"
    backup.parent.mkdir()
    backup.write_bytes(b"copy")
    ids = ["%064x" % i for i in range(1, 7)]
    docker = r"""
mode=$1
shift
docker() {
    case "$1/$2" in
        container/inspect)
            case "$4" in
                *postgresql*) echo "volume/$volume"; return ;;
                *Mounts*)
                    case "$mode" in
                        anonymous) printf 'volume:/data:%064d;' 99 ;;
                        foreign) echo 'bind:/data:;' ;;
                    esac
                    return 0 ;;
            esac
            case "$5" in
                *-api-1) i=1 ;; *-postgres-1) i=2 ;; *-redis-1) i=3 ;;
                *-worker-1) i=4 ;; *-beat-1) i=5 ;; *-migrations-1) i=6 ;;
                *) return 1 ;;
            esac
            owner=$project
            if [ "$mode" = wrong_owner ] && [ "$i" = 4 ]; then owner=other; fi
            printf '%064d|/%s|%s|%s|%s/releases/0.1.0-%064d\n' "$i" "$5" "$owner" "$service" "$root" 1 ;;
        container/ls)
            if [ "$7" = "volume=$volume" ]; then
                printf '%064d\n' 2
                if [ "$mode" = shared_db ]; then printf '%064d\n' 9; fi
                return 0
            fi
            if ! grep -q '^container rm' commands; then
                printf '%064d\n' 1 2 3 4 5 6
                if [ "$mode" = extra ]; then printf '%064d\n' 7; fi
            fi ;;
        network/inspect)
            case "$4" in
                *Containers*) if [ "$mode" = shared ]; then printf '%064d\n' 7; fi ;;
                *) printf '%064d|%s|%s|default\n' 8 "$network" "$project" ;;
            esac ;;
        volume/inspect)
            case "$mode" in
                changed) echo "$volume|local|$project|postgres_data|new" ;;
                unrelated) echo "$volume|local|other|postgres_data|old" ;;
                *) echo "$volume|local|$project|postgres_data|old" ;;
            esac ;;
        container/stop|container/rm|network/rm|volume/rm)
            echo "$@" >>commands
            [ "$mode" != "$1/$2" ] ;;
        *) return 1 ;;
    esac
}
"""

    def run(action, key="", mode="normal", expected=0, locked=False):
        commands.write_text("")
        lock = ("flock", str(root)) if locked else ()
        result = subprocess.run((
            *lock, "flock", "-n", "-E", "75", str(root), "/bin/sh", "-eu", "-c", docker + UNINSTALL_SCRIPT, "test", mode,
            str(root), project, digest, "\n".join(ids[:3]), action, key,
        ), capture_output=True, timeout=5)
        assert result.returncode == expected, result.stderr
        return result.stdout.decode().strip()

    key = run("preview")
    assert len(key) == 64 and not commands.read_text()
    run("purge", key, expected=75, locked=True)
    assert not commands.read_text() and env.exists()
    for mode in ("foreign", "changed", "extra", "shared", "shared_db", "unrelated", "wrong_owner"):
        run("purge", key, mode, 20)
        assert not commands.read_text() and env.exists()
    run("purge", "0" * 64, expected=20)
    assert not commands.read_text()
    for mode, code in (("container/stop", 40), ("container/rm", 41), ("network/rm", 41), ("volume/rm", 43)):
        run("purge", key, mode, code)
        assert env.exists()
        if code != 43:
            assert "volume rm" not in commands.read_text()
    assert run("keep", key) == "keep"
    assert "volume rm" not in commands.read_text() and env.exists()
    assert f"container rm --volumes {ids[2]}" in commands.read_text()
    assert run("purge", run("preview", mode="anonymous"), "anonymous") == "purge"
    assert commands.read_text().splitlines()[-1] == f"volume rm {project}_postgres_data"
    assert not env.exists() and backup.read_bytes() == b"copy"
