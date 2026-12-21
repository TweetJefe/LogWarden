from typing import Annotated

from fastapi import Depends, Response

from logwarden.auth.current_user import CurrentUserDependency
from logwarden.auth.router import AUTH_HEADERS
from logwarden.db.dependencies import SessionDependency
from logwarden.model_profiles.repository import ProfileRepository
from logwarden.model_profiles.service import ProfileService


def get_profile_repository(session: SessionDependency) -> ProfileRepository:
    return ProfileRepository(session)


ProfileRepositoryDependency = Annotated[ProfileRepository, Depends(get_profile_repository)]


def get_profile_service(
    repository: ProfileRepositoryDependency, user: CurrentUserDependency, response: Response,
) -> ProfileService:
    response.headers.update(AUTH_HEADERS)
    return ProfileService(repository, user.id)


ProfileServiceDependency = Annotated[ProfileService, Depends(get_profile_service)]
