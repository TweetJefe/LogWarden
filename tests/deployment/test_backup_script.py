import hashlib
import subprocess
import sys
from uuid import uuid4

import pytest

from logwarden.deployment.backup_script import BACKUP_SCRIPT


@pytest.mark.skipif(sys.platform != "linux", reason="Requires Linux permissions and shell")
def test_linux_backup_publication_and_restore_failures(tmp_path):
    root = tmp_path / "test installation"
    root.mkdir(mode=0o700)
    env = root / ".env"
    project = "logwarden-" + "a" * 16
    env.write_text(f"COMPOSE_PROJECT_NAME={project}\n")
    env.chmod(0o600)
    digest = hashlib.sha256(env.read_bytes()).hexdigest()
    commands = root / "commands"
    docker = r"""
docker() {
    case "$1" in
        container)
            case "$4" in
                '{{.Id}}') echo ids ;;
                '{{.State.Health.Status}}') printf 'healthy\nhealthy\nhealthy\n' ;;
                *) case "$5" in
                    *-worker-1) echo "$project/worker" ;;
                    *-beat-1) echo "$project/beat" ;;
                esac ;;
            esac ;;
        start|stop) echo "$1" >>commands ;;
        exec)
            shift
            if [ "$1" = -i ]; then shift; fi
            shift
            case "$1" in
                psql)
                    case "$*" in
                        *version_num*) echo ab12 ;;
                        *EXISTS*) echo t ;;
                        *RENAME*) echo switch >>commands; [ "$fail" != switch ] ;;
                        *auth_sessions*) echo revoke >>commands ;;
                        *) return 1 ;;
                    esac ;;
                pg_dump) echo dump >>commands; [ "$fail" != dump ] || return 1; printf 'sample' ;;
                pg_restore) [ "$(cat)" = sample ] && [ "$fail" != restore ] ;;
                createdb|dropdb) echo "$1" >>commands ;;
                *) return 1 ;;
            esac ;;
        *) return 1 ;;
    esac
}
"""

    def run(operation, backup=None, fail="none", expected=0):
        commands.write_text("")
        result = subprocess.run((
            "/bin/sh", "-eu", "-c", "fail=$1; shift\n" + docker + BACKUP_SCRIPT, "logwarden",
            fail, str(root), project, "0.1.0", digest, "ids", operation, uuid4().hex,
            backup[0] if backup else "", backup[6] if backup else "",
        ), capture_output=True, timeout=5)
        assert result.returncode == expected, result.stderr
        assert not list((root / "backups").glob(".pending.*"))
        return result.stdout.decode().strip()

    assert not run("list")
    run("create", fail="dump", expected=32)
    assert not run("list")
    manual = run("create").split("|")
    assert run("list").split("|") == manual and manual[2] == "manual"
    settings = root / "backup-secrets" / f"{digest}.env"
    dump = root / "backups" / f"{manual[0]}.dump"
    assert settings.read_bytes() == env.read_bytes()
    assert settings.stat().st_mode & 0o777 == dump.stat().st_mode & 0o777 == 0o600
    run("restore", manual, "restore", 33)
    assert commands.read_text().splitlines() == ["createdb", "dropdb"]
    run("restore", manual, "dump", 32)
    assert commands.read_text().splitlines() == ["createdb", "revoke", "stop", "dump", "start", "dropdb"]
    run("restore", manual, "switch", 35)
    assert commands.read_text().splitlines()[-3:] == ["switch", "start", "dropdb"]
    safety = run("restore", manual).split("|")
    assert safety[2] == "safety" and safety[0] != manual[0]
    assert commands.read_text().splitlines() == ["createdb", "revoke", "stop", "dump", "switch", "start", "dropdb"]
    dump.write_bytes(b"tamper")
    run("restore", manual, expected=30)
    assert not commands.read_text()
    dump.unlink()
    dump.symlink_to(settings)
    run("download", manual, expected=30)
    assert not commands.read_text()
