from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar, Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from logwarden.git_integrations.enums import GitProviderErrorCode, GitProviderType
from logwarden.git_integrations.schemas import GitExternalId, GitRepositoryMetadata, GitRepositoryResponse

if TYPE_CHECKING:
    import httpx

    from logwarden.git_integrations.credentials import GitCredentials

MAX_PAGE_SIZE = 100


class GitAccount(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    external_id: GitExternalId
    login: str = Field(min_length=1, max_length=255, pattern=r"^[^\s\p{C}]+$")


GitOperationStatus = Literal["ok", "disabled", "missing_token"] | GitProviderErrorCode


class GitConnectionCheck(BaseModel):
    status: GitOperationStatus
    account: GitAccount | None = None
    latency_ms: int | None = Field(default=None, ge=0)


class GitRepositoryQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, str_strip_whitespace=True)

    page: int = Field(default=1, ge=1, le=2**31 - 1)
    per_page: int = Field(default=25, ge=1, le=MAX_PAGE_SIZE)
    search: str | None = Field(default=None, min_length=1, max_length=255, pattern=r"^[^\p{C}]+$")


class GitRepositoryFilters(GitRepositoryQuery):
    model_config = ConfigDict(strict=False)


class GitRepositoryPage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    items: tuple[GitRepositoryMetadata, ...] = Field(max_length=MAX_PAGE_SIZE)
    has_more: bool = Field(strict=True)

    @model_validator(mode="after")
    def check_repositories(self) -> Self:
        if len({item.external_id for item in self.items}) != len(self.items):
            raise ValueError("Duplicate repository ID in provider response")
        return self


class GitRepositoryDiscovery(GitRepositoryPage):
    status: GitOperationStatus
    latency_ms: int | None = Field(default=None, ge=0)
    page: int
    per_page: int


class GitRepositoryLookup(BaseModel):
    status: GitOperationStatus
    latency_ms: int | None = Field(default=None, ge=0)
    repository: GitRepositoryMetadata | None = None


class GitRepositoryImport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    external_id: GitExternalId


class GitRepositoryImportResult(BaseModel):
    status: GitOperationStatus
    latency_ms: int | None = Field(default=None, ge=0)
    repository: GitRepositoryResponse | None = None


class ImportedRepositoryPage(BaseModel):
    page: int
    per_page: int
    items: tuple[GitRepositoryResponse, ...] = Field(max_length=MAX_PAGE_SIZE)
    has_more: bool


class GitProvider(Protocol):
    provider_type: ClassVar[GitProviderType]

    def __init__(self, credentials: GitCredentials, *, client: httpx.AsyncClient) -> None: ...

    async def check_connection(self) -> GitAccount: ...

    async def list_repositories(self, query: GitRepositoryQuery) -> GitRepositoryPage: ...

    async def get_repository(self, external_id: GitExternalId) -> GitRepositoryMetadata: ...
