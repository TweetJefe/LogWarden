from collections.abc import Iterator

from logwarden.core.config import Settings
from logwarden.logs.exceptions import LogSourceError
from logwarden.logs.parser import ParsedLogEntry
from logwarden.logs.sources import FileLogSource


class LogSourceClient:
    def __init__(self, settings: Settings):
        self.root = settings.log_source_root
        self.sources = settings.log_sources

    def read(self, service_name: str) -> Iterator[ParsedLogEntry]:
        path = self.sources.get(service_name)
        if path is None:
            raise LogSourceError(f"No log source configured for service '{service_name}'")
        return FileLogSource(self.root).read(path)
