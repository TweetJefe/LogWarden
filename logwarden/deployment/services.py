from pydantic import BaseModel, ConfigDict, Field, model_validator

REQUIRED_SERVICES = frozenset({"postgres", "redis", "api", "worker", "beat"})
STATUS_FORMAT = "{{.Service}}|{{.State}}|{{.Health}}|{{.ExitCode}}"


class StartedServices(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    healthy: tuple[str, ...]
    migration_exit_code: int = Field(strict=True, ge=0, le=0)

    @model_validator(mode="after")
    def check_services(self):
        if len(self.healthy) != len(REQUIRED_SERVICES) or set(self.healthy) != REQUIRED_SERVICES:
            raise ValueError("Expected one healthy container per service")
        return self

    @classmethod
    def from_compose(cls, output: str):
        healthy = []
        migrated = False
        for line in output.splitlines():
            fields = line.split("|")
            if len(fields) != 4:
                raise ValueError("Invalid Compose status")
            service, state, health, code = fields
            if service == "migrations":
                if migrated or state != "exited" or code != "0":
                    raise ValueError("Migrations did not complete successfully")
                migrated = True
            elif service in REQUIRED_SERVICES and state == "running" and health == "healthy":
                healthy.append(service)
            else:
                raise ValueError("Unexpected or unhealthy service")
        if not migrated:
            raise ValueError("Missing migrations container")
        return cls(healthy=tuple(sorted(healthy)), migration_exit_code=0)
