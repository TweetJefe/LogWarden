import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from logwarden.deployment.schemas import DeploymentPlan, Port, ServerTarget


class SavedProfile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True, str_strip_whitespace=True)

    id: UUID = Field(default_factory=uuid4)
    name: str = Field(min_length=1, max_length=80)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        if not value.isprintable():
            raise ValueError("Invalid server name")
        return value


class ServerProfile(SavedProfile):
    server: ServerTarget
    api_port: Port = 8000
    private_key: Path = Field(repr=False)
    install_dir: str = "/opt/logwarden"

    @field_validator("private_key")
    @classmethod
    def validate_key(cls, value: Path) -> Path:
        if not value.is_absolute() or not value.name or not str(value).isprintable():
            raise ValueError("Expected an absolute key path")
        return value

    @field_validator("install_dir")
    @classmethod
    def validate_directory(cls, value: str) -> str:
        return DeploymentPlan.validate_directory(value)

    @model_validator(mode="after")
    def check_ports(self):
        if self.server.port == self.api_port:
            raise ValueError("SSH and API ports must differ")
        return self


class ProfileError(Exception):
    pass


class DuplicateProfile(ProfileError):
    pass


class ProfileStore[Profile: SavedProfile]:
    model: type[Profile]
    filename: str

    def __init__(self, path: Path | None = None):
        self.path = path or Path.home() / ".logwarden" / self.filename

    @contextmanager
    def _database(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with closing(sqlite3.connect(self.path, timeout=0.25, autocommit=True)) as db:
                db.execute("""
                    CREATE TABLE IF NOT EXISTS servers (
                        id TEXT PRIMARY KEY,
                        name_key TEXT NOT NULL UNIQUE,
                        profile TEXT NOT NULL
                    )
                """)
                yield db
        except sqlite3.IntegrityError:
            raise DuplicateProfile("A server with this name is already saved.") from None
        except (OSError, sqlite3.Error):
            raise ProfileError("Could not open the server list. Check access to ~/.logwarden.") from None

    def entries(self) -> list[Profile]:
        with self._database() as db:
            rows = db.execute("SELECT id, name_key, profile FROM servers ORDER BY name_key")
            profiles = []
            for key, name, data in rows:
                try:
                    profile = self.model.model_validate_json(data)
                except ValidationError:
                    raise ProfileError("Corrupt server profile. Check the local server list.") from None
                if str(profile.id) != key or profile.name.casefold() != name:
                    raise ProfileError("The local server list is corrupted.")
                profiles.append(profile)
            return profiles

    def save(self, profile: Profile, *, previous: Profile | None = None) -> None:
        with self._database() as db:
            values = (profile.name.casefold(), profile.model_dump_json(), str(profile.id))
            if previous is None:
                db.execute("INSERT INTO servers (name_key, profile, id) VALUES (?, ?, ?)", values)
            else:
                result = db.execute(
                    "UPDATE servers SET name_key = ?, profile = ? WHERE id = ? AND profile = ?",
                    (*values, previous.model_dump_json()),
                )
                if result.rowcount != 1:
                    raise ProfileError("Profile changed or deleted. Refresh the server list.")

    def remove(self, profile: Profile) -> None:
        with self._database() as db:
            result = db.execute(
                "DELETE FROM servers WHERE id = ? AND profile = ?", (str(profile.id), profile.model_dump_json()),
            )
            if result.rowcount != 1:
                raise ProfileError("Profile changed or deleted. Refresh the server list.")


class ServerProfiles(ProfileStore[ServerProfile]):
    model = ServerProfile
    filename = "servers.sqlite3"
