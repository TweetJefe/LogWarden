import re
from ipaddress import ip_address
from pathlib import PurePosixPath
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Port = Annotated[int, Field(strict=True, ge=1, le=65535)]
ReleaseVersion = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}$")]
DNS_LABEL = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?")


class ServerTarget(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    host: str = Field(min_length=1, max_length=253)
    username: str = Field(min_length=1, max_length=255, pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_.-]*[$]?$")
    port: Port = 22

    @field_validator("host")
    @classmethod
    def validate_host(cls, value: str) -> str:
        if "%" in value:
            raise ValueError("Expected a host without a zone identifier")
        try:
            return str(ip_address(value))
        except ValueError:
            pass
        labels = value.split(".")
        if all(label.isdecimal() for label in labels) or not all(DNS_LABEL.fullmatch(label) for label in labels):
            raise ValueError("Expected a hostname, IPv4 or IPv6 address")
        return value.lower()


class DeploymentPlan(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    server: ServerTarget
    version: ReleaseVersion
    update_existing: bool = Field(default=False, strict=True)
    install_dir: str = "/opt/logwarden"
    log_source_root: str | None = None
    api_port: Port = 8000
    postgres_port: Port = 15432
    redis_port: Port = 16379

    @property
    def service_ports(self) -> tuple[int, int, int]:
        return self.api_port, self.postgres_port, self.redis_port

    @field_validator("install_dir", "log_source_root")
    @classmethod
    def validate_directory(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value.startswith("/") or not value.isprintable() or "\\" in value:
            raise ValueError("Expected an absolute Linux directory")
        directory = value.rstrip("/")
        if not directory or any(part in {"", ".", ".."} for part in directory.split("/")[1:]):
            raise ValueError("Expected a non-root directory without traversal")
        return directory

    @model_validator(mode="after")
    def check_layout(self) -> Self:
        if len({self.server.port, *self.service_ports}) != 4:
            raise ValueError("SSH, API, PostgreSQL and Redis must use distinct ports")
        if self.log_source_root and PurePosixPath(self.install_dir).is_relative_to(self.log_source_root):
            raise ValueError("The log source must not expose the installation directory")
        return self
