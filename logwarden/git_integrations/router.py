from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Path, Query, status

from logwarden.auth.authorization import AUTHORIZATION_RESPONSES
from logwarden.git_integrations.contracts import (
    GitConnectionCheck, GitRepositoryDiscovery, GitRepositoryFilters, GitRepositoryImport,
    GitRepositoryImportResult, GitRepositoryLookup, ImportedRepositoryPage,
)
from logwarden.git_integrations.dependencies import GitConnectionServiceDependency
from logwarden.git_integrations.schemas import (
    GitConnectionCreate, GitConnectionFilters, GitConnectionResponse, GitConnectionUpdate, GitTokenUpdate,
)

router = APIRouter(prefix="/git-connections", tags=["git-connections"], responses=AUTHORIZATION_RESPONSES)

NOT_FOUND = {404: {"description": "Git connection not found"}}
DUPLICATE = {409: {"description": "Git connection name already exists"}}
TOKEN_UNAVAILABLE = {503: {"description": "Git token storage unavailable"}}


@router.post("", status_code=status.HTTP_201_CREATED, responses=DUPLICATE)
async def create_git_connection(
    data: GitConnectionCreate, service: GitConnectionServiceDependency,
) -> GitConnectionResponse:
    return await service.create(data)


@router.get("")
async def list_git_connections(
    filters: Annotated[GitConnectionFilters, Query()], service: GitConnectionServiceDependency,
) -> list[GitConnectionResponse]:
    return await service.list_connections(filters)


@router.get("/{connection_id}", responses=NOT_FOUND)
async def get_git_connection(connection_id: UUID, service: GitConnectionServiceDependency) -> GitConnectionResponse:
    return await service.get(connection_id)


@router.get(
    "/{connection_id}/repositories", responses=NOT_FOUND | TOKEN_UNAVAILABLE,
    description="Search accessible repositories without importing them. Check status before using items and has_more.",
)
async def list_git_repositories(
    connection_id: UUID, filters: Annotated[GitRepositoryFilters, Query()], service: GitConnectionServiceDependency,
) -> GitRepositoryDiscovery:
    return await service.list_repositories(connection_id, filters)


@router.get(
    "/{connection_id}/repositories/{external_id}", responses=NOT_FOUND | TOKEN_UNAVAILABLE,
    description="Fetch current metadata by provider ID. A missing remote repository returns status not_found.",
)
async def get_git_repository(
    connection_id: UUID, external_id: Annotated[int, Path(gt=0, le=2**63 - 1)], service: GitConnectionServiceDependency,
) -> GitRepositoryLookup:
    return await service.get_repository(connection_id, external_id)


@router.post(
    "/{connection_id}/imported-repositories",
    responses=NOT_FOUND | TOKEN_UNAVAILABLE | {409: {"description": "Git connection or repository changed during import"}},
    description="Fetch current metadata and save or refresh the repository. Only status ok confirms a saved import.",
)
async def import_git_repository(
    connection_id: UUID, data: GitRepositoryImport, service: GitConnectionServiceDependency,
) -> GitRepositoryImportResult:
    return await service.import_repository(connection_id, data.external_id)


@router.get(
    "/{connection_id}/imported-repositories", responses=NOT_FOUND,
    description="List saved metadata without contacting the Git provider. Search matches the saved path.",
)
async def list_imported_git_repositories(
    connection_id: UUID, filters: Annotated[GitRepositoryFilters, Query()], service: GitConnectionServiceDependency,
) -> ImportedRepositoryPage:
    return await service.list_imported(connection_id, filters)


@router.patch("/{connection_id}", responses=NOT_FOUND | DUPLICATE)
async def update_git_connection(
    connection_id: UUID, data: GitConnectionUpdate, service: GitConnectionServiceDependency,
) -> GitConnectionResponse:
    return await service.update(connection_id, data)


@router.put(
    "/{connection_id}/token", responses=NOT_FOUND | TOKEN_UNAVAILABLE,
    description="Store or replace the access token. Send an explicit null token to clear it.",
)
async def update_git_token(
    connection_id: UUID, data: GitTokenUpdate, service: GitConnectionServiceDependency,
) -> GitConnectionResponse:
    return await service.update_token(connection_id, data)


@router.post(
    "/{connection_id}/test", responses=NOT_FOUND | TOKEN_UNAVAILABLE,
    description="Check the saved Git account. Inspect status even when HTTP returns 200.",
)
async def test_git_connection(connection_id: UUID, service: GitConnectionServiceDependency) -> GitConnectionCheck:
    return await service.test_connection(connection_id)


@router.delete(
    "/{connection_id}", status_code=status.HTTP_204_NO_CONTENT,
    responses=NOT_FOUND | {409: {"description": "Git connection is used by a repository"}},
)
async def delete_git_connection(connection_id: UUID, service: GitConnectionServiceDependency) -> None:
    await service.delete(connection_id)
