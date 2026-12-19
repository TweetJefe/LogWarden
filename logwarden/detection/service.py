from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.exc import IntegrityError

from logwarden.detection.exceptions import MissingRuleFilterError, RuleNotFoundError
from logwarden.detection.models import DetectionRule
from logwarden.detection.repository import RuleRepository
from logwarden.detection.schemas import (
    DetectionGroupResponse,
    DetectionResponse,
    RuleCreate,
    RuleResponse,
    RuleUpdate,
)
from logwarden.services.exceptions import ServiceConflictError, ServiceNotFoundError
from logwarden.services.repository import ServiceRepository


class RuleService:
    def __init__(self, repository: RuleRepository, services: ServiceRepository):
        self.repository = repository
        self.services = services

    @asynccontextmanager
    async def _transaction(self, service_id: UUID, *, write: bool = False):
        try:
            async with self.repository.session.begin():
                if await self.services.get(service_id, lock=write) is None:
                    raise ServiceNotFoundError()
                yield
        except IntegrityError as exc:
            constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
            if constraint == "uq_detection_rules_service_name":
                raise ServiceConflictError("Rule name already exists for this service") from exc
            raise

    async def _get(self, service_id: UUID, rule_id: UUID) -> DetectionRule:
        rule = await self.repository.get(service_id, rule_id)
        if rule is None:
            raise RuleNotFoundError()
        return rule

    async def create(self, service_id: UUID, data: RuleCreate) -> RuleResponse:
        async with self._transaction(service_id, write=True):
            rule = DetectionRule(service_id=service_id, **data.model_dump())
            await self.repository.save(rule)
            return RuleResponse.model_validate(rule)

    async def get(self, service_id: UUID, rule_id: UUID) -> RuleResponse:
        async with self._transaction(service_id):
            return RuleResponse.model_validate(await self._get(service_id, rule_id))

    async def list_rules(self, service_id: UUID, limit: int, offset: int) -> list[RuleResponse]:
        async with self._transaction(service_id):
            rules = await self.repository.list_rules(service_id, limit, offset)
            return [RuleResponse.model_validate(rule) for rule in rules]

    async def update(self, service_id: UUID, rule_id: UUID, data: RuleUpdate) -> RuleResponse:
        async with self._transaction(service_id, write=True):
            rule = await self._get(service_id, rule_id)
            changes = data.model_dump(exclude_unset=True)
            changes = {key: value for key, value in changes.items() if getattr(rule, key) != value}
            if changes.get("level", rule.level) is None and changes.get("status_code", rule.status_code) is None:
                raise MissingRuleFilterError()
            if changes.keys() - {"name", "dedup_window_seconds"}:
                rule.matched_at = []
            if changes.keys() - {"name"}:
                rule.last_group_id = None
                rule.last_triggered_at = None
            if changes:
                for key, value in changes.items():
                    setattr(rule, key, value)
                rule.updated_at = datetime.now(UTC)
                await self.repository.save(rule)
            return RuleResponse.model_validate(rule)

    async def delete(self, service_id: UUID, rule_id: UUID) -> None:
        async with self._transaction(service_id, write=True):
            await self.repository.delete(await self._get(service_id, rule_id))

    async def history(
        self, service_id: UUID, limit: int, offset: int, rule_id: UUID | None, group_id: UUID | None,
    ) -> list[DetectionResponse]:
        async with self._transaction(service_id):
            events = await self.repository.history(service_id, limit, offset, rule_id, group_id)
            return [DetectionResponse.model_validate(event) for event in events]

    async def groups(
        self, service_id: UUID, limit: int, offset: int, rule_id: UUID | None,
    ) -> list[DetectionGroupResponse]:
        async with self._transaction(service_id):
            groups = await self.repository.groups(service_id, limit, offset, rule_id)
            return [DetectionGroupResponse.model_validate(group) for group in groups]
