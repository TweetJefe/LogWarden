from ipaddress import ip_address
from pathlib import Path
from uuid import UUID, uuid4

import httpx
from pydantic import Field, field_validator

from logwarden.desktop.api import API_PREFIX
from logwarden.desktop.server_profiles import DuplicateProfile, ProfileError, ProfileStore, SavedProfile, ServerProfiles


class Endpoint(SavedProfile):
    address: str = Field(max_length=1024)

    @field_validator("address")
    @classmethod
    def validate_address(cls, value: str) -> str:
        if not value.isprintable() or any(char in value for char in ("?", "#", "\\", " ")):
            raise ValueError("Invalid address")
        try:
            url = httpx.URL(value)
        except httpx.InvalidURL:
            raise ValueError("Invalid address") from None
        if not url.host or url.scheme not in {"https", "http"} or url.userinfo:
            raise ValueError("Invalid address")
        if url.port is not None and not 1 <= url.port <= 65535:
            raise ValueError("Invalid address")
        if url.scheme == "http" and url.host != "localhost" and not ip_address(url.host).is_loopback:
            raise ValueError("HTTPS required")
        return str(url).rstrip("/").removesuffix(API_PREFIX)


class Endpoints(ProfileStore[Endpoint]):
    model = Endpoint
    filename = "endpoints.sqlite3"


class Profiles:
    def __init__(self, directory: Path | None = None):
        self.stores = {
            "ssh": ServerProfiles(directory / ServerProfiles.filename if directory else None),
            "direct": Endpoints(directory / Endpoints.filename if directory else None),
        }

    def entries(self):
        items = [
            {"kind": kind, **profile.model_dump(mode="json")}
            for kind, store in self.stores.items()
            for profile in store.entries()
        ]
        return sorted(items, key=lambda item: item["name"].casefold())

    def resolve(self, data: dict):
        kind = data["kind"]
        store = self.stores[kind]
        profile = store.model.model_validate({key: value for key, value in data.items() if key != "kind"})
        if profile not in store.entries():
            raise ProfileError("Profile changed or deleted.")
        return profile

    def save(self, data: dict, previous: dict | None):
        kind = data["kind"]
        store = self.stores[kind]
        old = self.resolve(previous) if previous is not None else None
        if old is not None and not isinstance(old, store.model):
            raise ValueError("Connection type changed")
        fields = {key: value for key, value in data.items() if key not in {"id", "kind"}}
        if kind == "ssh":
            fields["private_key"] = Path(fields["private_key"]).expanduser()
        profile = store.model.model_validate(dict(fields, id=old.id if old else uuid4()))
        if any(item["name"].casefold() == profile.name.casefold() and UUID(item["id"]) != profile.id
               for item in self.entries()):
            raise DuplicateProfile("A server with this name is already saved.")
        store.save(profile, previous=old)
        return {"kind": kind, **profile.model_dump(mode="json")}

    def remove(self, data: dict):
        profile = self.resolve(data)
        self.stores[data["kind"]].remove(profile)
