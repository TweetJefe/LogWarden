from typing import Annotated, Literal

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field

from logwarden.logs.enums import LogLevel

MAX_MESSAGE_CHARS = 600
CommitSha = Annotated[str, Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")]


class EvidenceItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class LogEvidence(EvidenceItem):
    source: Literal["log"] = "log"
    line_number: int = Field(strict=True, gt=0)
    timestamp: AwareDatetime
    level: LogLevel
    status_code: int | None = Field(default=None, strict=True, ge=100, le=599)
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)

    @staticmethod
    def reference_for(line_number: int) -> str:
        return f"log:{line_number}"

    @property
    def reference(self) -> str:
        return self.reference_for(self.line_number)


class GitEvidence(EvidenceItem):
    source: Literal["git"] = "git"
    committed_at: AwareDatetime | None = None
    commit_sha: CommitSha
    summary: str = Field(min_length=1, max_length=1200)

    @property
    def reference(self) -> str:
        return f"git:{self.commit_sha}"


class CodeEvidence(EvidenceItem):
    source: Literal["code"] = "code"
    commit_sha: CommitSha
    path: str = Field(min_length=1, max_length=512)
    snippet_id: int = Field(strict=True, gt=0)
    line_number: int = Field(strict=True, gt=0)

    @property
    def reference(self) -> str:
        return f"code:{self.commit_sha}:{self.snippet_id}:{self.line_number}"


class ApiEvidence(EvidenceItem):
    source: Literal["api"] = "api"
    line_number: int | None = Field(default=None, strict=True, gt=0)
    request_id: str = Field(pattern=r"^[a-zA-Z0-9._:-]{1,128}$")
    timestamp: AwareDatetime
    method: str = Field(pattern=r"^[A-Z]{1,16}$")
    route: str = Field(pattern=r"^/[^?#\s]*$", max_length=512)
    status_code: int = Field(strict=True, ge=100, le=599)

    @property
    def reference(self) -> str:
        return f"api:{self.request_id}"


Evidence = Annotated[LogEvidence | GitEvidence | ApiEvidence | CodeEvidence, Field(discriminator="source")]


def unique_references(items: tuple[Evidence, ...]) -> tuple[Evidence, ...]:
    if len({item.reference for item in items}) != len(items):
        raise ValueError("Duplicate evidence reference")
    api_lines = [item.line_number for item in items if isinstance(item, ApiEvidence) and item.line_number is not None]
    if len(set(api_lines)) != len(api_lines):
        raise ValueError("Duplicate API source line")
    return items


EvidenceSet = Annotated[tuple[Evidence, ...], AfterValidator(unique_references)]
