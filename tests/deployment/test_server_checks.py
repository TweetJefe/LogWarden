import asyncio
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from logwarden.deployment.contracts import CommandResult
from logwarden.deployment.diagnostics import DiagnosticIssue, ResourceTargets
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.schemas import DeploymentPlan, ServerTarget
from logwarden.deployment.server_checks import ServerChecks
from logwarden.deployment.state import (
    DeploymentState,
    DeploymentStatus,
    DeploymentStep,
    FailureCode,
    InvalidDeploymentTransition,
)

pytestmark = pytest.mark.anyio
GIB = 1024**3


def inspecting(**options):
    plan = DeploymentPlan(server=ServerTarget(host="node", username="deploy"), version="v1", **options)
    return DeploymentState(plan=plan).start().complete_step(DeploymentStep.CONNECT)


@pytest.fixture
def probes():
    return {
        "uname": "Linux x86_64",
        "cat": 'NAME="Debian GNU/Linux"\nID=debian\nVERSION_ID="12"',
        "memory": "4194304\n2097152",
        "id": "1000",
        "sh": f"writable\n     Avail\n {10 * GIB}",
        "ports": "checked",
    }


def session_for(probes):
    async def execute(argv, *, timeout):
        assert timeout == 10
        command = argv[0]
        if command == "awk":
            command = "memory" if argv[-1] == "/proc/meminfo" else "ports"
        if command == "test":
            return CommandResult(probes.get(argv, 0), "", "")
        if command == "realpath":
            return CommandResult(0, probes.get(argv, argv[-1]) + "\n", "")
        result = probes[command]
        if isinstance(result, CommandResult):
            return result
        return CommandResult(0, result + "\n", "")

    session = AsyncMock()
    session.execute.side_effect = execute
    return session


@pytest.mark.parametrize(("distribution", "version", "architecture"), [
    ("ubuntu", "22.04", "x86_64"), ("ubuntu", "24.04", "aarch64"),
    ("debian", "12", "aarch64"), ("debian", "13", "x86_64"),
])
async def test_supported_server_pauses_for_confirmation(probes, distribution, version, architecture):
    probes["cat"] = f"ID={distribution}\nVERSION_ID='{version}'"
    probes["uname"] = f"Linux {architecture}"
    session = session_for(probes)
    before = inspecting()
    state = await ServerChecks(session).run(before)
    assert state.id == before.id and state.status == DeploymentStatus.AWAITING_CONFIRMATION
    report = state.diagnostics
    assert (report.distribution, report.version, report.architecture) == (distribution, version, architecture)
    assert report.uid == 1000 and report.disk_free_bytes == 10 * GIB
    assert report.memory_bytes == 4 * GIB and report.memory_available_bytes == 2 * GIB
    assert not report.blockers and not report.warnings and report.logs_readable is None
    assert state.confirm().diagnostics == report
    assert DeploymentState.model_validate_json(state.model_dump_json()) == state
    session.upload.assert_not_awaited()


async def test_configured_ports_and_paths_are_passed_separately(probes):
    install = "/srv/team's service"
    logs = "/var/log/check out"
    state = inspecting(install_dir=install, log_source_root=logs, api_port=9000, redis_port=6379, postgres_port=5432)
    probes["ports"] = "9000\n9000\n5432\nchecked"
    probes[("test", "-e", "/etc/os-release")] = 1
    probes[("test", "-e", "/proc/net/tcp6")] = 1
    session = session_for(probes)
    result = await ServerChecks(session).run(state)
    commands = [call.args[0] for call in session.execute.await_args_list]
    assert ("cat", "/usr/lib/os-release") in commands
    assert ("realpath", "-m", "--", install) in commands
    install_command, = [args for args in commands if args[0] == "sh"]
    assert install_command[-1] == install and install not in install_command[2]
    ports, = [args for args in commands if args[-1] == "/proc/net/tcp"]
    assert {"api=9000", "postgres=5432", "redis=6379"} <= set(ports)
    assert result.diagnostics.busy_ports == (5432, 9000)
    assert result.diagnostics.blockers == (DiagnosticIssue.PORT_IN_USE,)
    assert result.failure == FailureCode.NOT_READY
    with pytest.raises(InvalidDeploymentTransition):
        result.confirm()


async def test_reports_all_blockers_and_does_not_accept_another_plan(probes):
    probes["cat"] = 'ID=ubuntu\nVERSION_ID="20.04"'
    probes["uname"] = "Linux riscv64"
    probes["sh"] = "denied\nAvail\n0"
    probes["ports"] = "15432\n16379\nchecked"
    probes[("test", "-x", "/logs")] = 1
    probes[("realpath", "-m", "--", "/logs")] = "/opt"
    state = await ServerChecks(session_for(probes)).run(inspecting(log_source_root="/logs"))
    assert state.status == DeploymentStatus.FAILED and state.failure == FailureCode.UNSUPPORTED_SERVER
    assert set(state.diagnostics.blockers) == {
        DiagnosticIssue.UNSUPPORTED_OS, DiagnosticIssue.UNSUPPORTED_ARCHITECTURE, DiagnosticIssue.DISK_FULL,
        DiagnosticIssue.INSTALL_NOT_WRITABLE, DiagnosticIssue.LOGS_NOT_READABLE,
        DiagnosticIssue.UNSAFE_PATH, DiagnosticIssue.PORT_IN_USE,
    }
    with pytest.raises(InvalidDeploymentTransition):
        inspecting().complete_diagnostics(state.diagnostics)
    with pytest.raises(ValidationError):
        DeploymentState.model_validate(state.model_dump() | {"failure": None, "status": "awaiting_confirmation"})


@pytest.mark.parametrize("flag", ["-d", "-r", "-x"])
async def test_requires_existing_readable_searchable_log_source(probes, flag):
    probes[("test", flag, "/logs")] = 1
    state = await ServerChecks(session_for(probes)).run(inspecting(log_source_root="/logs"))
    assert state.failure == FailureCode.PERMISSION_DENIED
    assert state.diagnostics.blockers == (DiagnosticIssue.LOGS_NOT_READABLE,)


async def test_low_resources_warn_without_blocking(probes):
    probes["memory"] = "1048576\n524288"
    probes["sh"] = f"writable\nAvail\n{GIB}"
    checks = ServerChecks(session_for(probes))
    state = await checks.run(inspecting())
    assert state.diagnostics.warnings == (DiagnosticIssue.LOW_MEMORY, DiagnosticIssue.LOW_DISK)
    assert state.confirm().step == DeploymentStep.PREPARE_DOCKER
    targets = ResourceTargets(memory_bytes=GIB, disk_bytes=GIB)
    assert not (await checks.run(inspecting(), targets=targets)).diagnostics.warnings


@pytest.mark.parametrize(("probe", "output"), [
    ("uname", "Linux"), ("cat", "ID=ubuntu"), ("cat", "ID=ubuntu\nVERSION_ID=24.04\nID=other"),
    ("id", "-1"), ("memory", "0\n0"), ("memory", "2048 kB"), ("memory", "1\n2"), ("sh", "writable\nAvail\nunknown"),
    ("ports", "80\nchecked"), ("ports", ""), ("ports", "invalid\nchecked"), ("ports", CommandResult(127, "", "private stderr")),
    (("realpath", "-m", "--", "/opt/logwarden"), "relative"),
])
async def test_bad_output_cannot_confirm_installation(probes, probe, output):
    probes[probe] = output
    state = await ServerChecks(session_for(probes)).run(inspecting())
    assert state.failure == FailureCode.COMMAND_FAILED and state.diagnostics is None
    assert "private stderr" not in state.model_dump_json()


async def test_non_linux_stops_before_linux_commands(probes):
    probes["uname"] = "Darwin arm64"
    session = session_for(probes)
    state = await ServerChecks(session).run(inspecting())
    assert state.failure == FailureCode.UNSUPPORTED_SERVER
    session.execute.assert_awaited_once_with(("uname", "-sm"), timeout=10)


async def test_only_diagnostics_can_run_and_transport_failures_are_preserved(probes):
    session = session_for(probes)
    checks = ServerChecks(session)
    with pytest.raises(InvalidDeploymentTransition):
        await checks.run(inspecting().cancel())
    session.execute.assert_not_awaited()
    session.execute.side_effect = SSHError(FailureCode.TIMEOUT)
    failed = await checks.run(inspecting())
    assert failed.step == DeploymentStep.DIAGNOSTICS and failed.failure == FailureCode.TIMEOUT
    session.execute.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await checks.run(inspecting())


@pytest.mark.parametrize("ports", [
    {"postgres_port": 22}, {"redis_port": 8000}, {"postgres_port": 16379},
    {"api_port": 15432}, {"redis_port": 65536}, {"postgres_port": True},
])
async def test_all_ports_must_be_valid_and_distinct(ports):
    with pytest.raises(ValidationError):
        inspecting(**ports)
