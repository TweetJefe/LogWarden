from dataclasses import dataclass
from typing import Annotated

from pydantic import AfterValidator, Field


def _validate_path(path: str) -> str:
    if (
        not path.isprintable() or any(char in path for char in "\\:*?[]")
        or any(not part or part.startswith(".") or part != part.strip() for part in path.split("/"))
    ):
        raise ValueError("Expected a repository-relative file or directory without wildcards")
    return path


SourcePrefix = Annotated[str, Field(min_length=1, max_length=256), AfterValidator(_validate_path)]
SourcePaths = Annotated[tuple[SourcePrefix, ...], Field(max_length=32)]


@dataclass(frozen=True, slots=True)
class CodeAccess:
    allowed: tuple[str, ...] = ()
    denied: tuple[str, ...] = ()

    def permits(self, path: str) -> bool:
        def matches(prefix: str) -> bool:
            return path == prefix or path.startswith(prefix + "/")

        return (not self.allowed or any(map(matches, self.allowed))) and not any(map(matches, self.denied))

    def grep_paths(self) -> tuple[str, ...]:
        return (
            *(f":(top,literal){path}" for path in self.allowed),
            *(f":(top,literal,exclude){path}" for path in self.denied),
        )
