from typing import Annotated

from fastapi import Depends

from logwarden.db.dependencies import SessionDependency
from logwarden.detection.repository import RuleRepository
from logwarden.detection.service import RuleService
from logwarden.services.dependencies import ServiceRepositoryDependency


def get_rule_repository(session: SessionDependency) -> RuleRepository:
    return RuleRepository(session)


RuleRepositoryDependency = Annotated[RuleRepository, Depends(get_rule_repository)]


def get_rule_service(repository: RuleRepositoryDependency, services: ServiceRepositoryDependency) -> RuleService:
    return RuleService(repository, services)


RuleServiceDependency = Annotated[RuleService, Depends(get_rule_service)]
