import pytest
from pydantic import ValidationError

from logwarden.deployment.contracts import CommandResult
from logwarden.deployment.schemas import DeploymentPlan, ServerTarget


@pytest.mark.parametrize(("host", "expected"), [
    ("node-1.LAN", "node-1.lan"),
    ("localhost", "localhost"),
    ("192.0.2.1", "192.0.2.1"),
    ("2001:0db8::1", "2001:db8::1"),
])
def test_server_target(host, expected):
    target = ServerTarget(host=host, username="deploy")
    assert target.host == expected and target.port == 22


@pytest.mark.parametrize("host", [
    "", "example.test:22", "ssh://example.test", "user@example.test", "192.0.2.999",
    "example..test", "-host", "server/path", "example.test\n", "::1%eth0", "a" * 64 + ".test",
])
def test_reject_invalid_hosts(host):
    with pytest.raises(ValidationError):
        ServerTarget(host=host, username="deploy")


@pytest.mark.parametrize("username", ["", "-option", "two words", "user@example.test", "root\n"])
def test_reject_invalid_usernames(username):
    with pytest.raises(ValidationError):
        ServerTarget(host="localhost", username=username)


@pytest.mark.parametrize("port", [True, 0, -1, 65536, 22.0, "22"])
def test_validate_ports_without_coercion(port):
    with pytest.raises(ValidationError):
        ServerTarget(host="localhost", username="deploy", port=port)
    with pytest.raises(ValidationError):
        DeploymentPlan(server=ServerTarget(host="localhost", username="deploy"), version="v1", api_port=port)


def test_plan_defaults_and_remote_paths():
    server = ServerTarget(host="node", username="deploy")
    plan = DeploymentPlan(server=server, version="v0.1.0", log_source_root="/var/log/payments/")
    assert plan.api_port == 8000 and plan.install_dir == "/opt/logwarden"
    assert plan.log_source_root == "/var/log/payments"
    assert DeploymentPlan.model_validate_json(plan.model_dump_json()) == plan
    with pytest.raises(ValidationError):
        plan.api_port = 9000
    with pytest.raises(ValidationError):
        plan.server.host = "other"


@pytest.mark.parametrize("path", ["", "/", "//", "./app", "C:\\logs", "/opt/../etc", "/./app", "/a//b", "/a\nb"])
def test_reject_invalid_remote_directories(path):
    server = ServerTarget(host="example.test", username="deploy")
    for field in ("install_dir", "log_source_root"):
        with pytest.raises(ValidationError):
            DeploymentPlan(server=server, version="v1", **{field: path})


@pytest.mark.parametrize("logs", ["/opt", "/opt/logwarden/"])
def test_log_mount_cannot_expose_installation_files(logs):
    server = ServerTarget(host="node", username="deploy")
    with pytest.raises(ValidationError, match="installation directory"):
        DeploymentPlan(server=server, version="v1", log_source_root=logs)
    plan = DeploymentPlan(server=server, version="v1", log_source_root="/opt/logwarden/data/log-sources")
    assert plan.log_source_root == "/opt/logwarden/data/log-sources"


def test_reject_port_collision_and_invalid_version():
    server = ServerTarget(host="node", username="deploy", port=8000)
    with pytest.raises(ValidationError, match="distinct ports"):
        DeploymentPlan(server=server, version="v1")
    with pytest.raises(ValidationError):
        DeploymentPlan(server=server, version="../dev", api_port=8100)


def test_credentials_do_not_belong_to_deployment_data():
    server = {"host": "node", "username": "deploy"}
    secret = "sample-credential"
    for extra in ({"password": secret}, {"private_key": secret}):
        with pytest.raises(ValidationError) as error:
            ServerTarget(**server, **extra)
        assert secret not in str(error.value)
        with pytest.raises(ValidationError) as error:
            DeploymentPlan(server=server, version="v1", **extra)
        assert secret not in str(error.value)
    result = CommandResult(exit_code=1, stdout=secret, stderr=secret)
    assert secret not in repr(result)
