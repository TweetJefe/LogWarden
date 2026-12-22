from collections.abc import Iterator
from pathlib import Path

from logwarden.core.config import Settings
from logwarden.logs.exceptions import LogSourceError
from logwarden.logs.parser import ParsedLogEntry
from logwarden.logs.sources import FileLogSource


class LogSourceClient:
    def __init__(self, settings: Settings):
        self.root = settings.log_source_root
        self.sources = settings.log_sources

    def path_for(self, service_name: str) -> Path:
        path = self.sources.get(service_name)
        if path is None:
            raise LogSourceError(f"No log source configured for service '{service_name}'")
        return path

    def read(self, service_name: str) -> Iterator[ParsedLogEntry]:
        return self.read_path(self.path_for(service_name))

    def read_path(self, path: Path) -> Iterator[ParsedLogEntry]:
        yield from FileLogSource(self.root).read(path)
