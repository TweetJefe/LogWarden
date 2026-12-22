from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status

from logwarden.auth.authorization import AUTHORIZATION_RESPONSES, require_permission
from logwarden.auth.permissions import Permission
from logwarden.detection.dependencies import RuleServiceDependency
from logwarden.detection.schemas import (
    DetectionGroupResponse,
    DetectionResponse,
    RuleCreate,
    RuleResponse,
    RuleUpdate,
)

router = APIRouter(
    prefix="/services/{service_id}",
    tags=["detection"],
    responses={**AUTHORIZATION_RESPONSES, 404: {"description": "Service or rule not found"}},
)
read = Depends(require_permission(Permission.SERVICE_READ))
manage = Depends(require_permission(Permission.SERVICE_MANAGE))
conflict = {409: {"description": "Duplicate rule name for this service"}}


@router.post("/detection-rules", dependencies=[manage], status_code=status.HTTP_201_CREATED, responses=conflict)
async def create_rule(service_id: UUID, data: RuleCreate, rules: RuleServiceDependency) -> RuleResponse:
    return await rules.create(service_id, data)


@router.get("/detection-rules", dependencies=[read])
async def list_rules(
    service_id: UUID, rules: RuleServiceDependency,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=2**63 - 1),
) -> list[RuleResponse]:
    return await rules.list_rules(service_id, limit, offset)


@router.get("/detection-rules/{rule_id}", dependencies=[read])
async def get_rule(service_id: UUID, rule_id: UUID, rules: RuleServiceDependency) -> RuleResponse:
    return await rules.get(service_id, rule_id)


@router.patch("/detection-rules/{rule_id}", dependencies=[manage], responses=conflict)
async def update_rule(
    service_id: UUID, rule_id: UUID, data: RuleUpdate, rules: RuleServiceDependency,
) -> RuleResponse:
    return await rules.update(service_id, rule_id, data)


@router.delete("/detection-rules/{rule_id}", dependencies=[manage], status_code=status.HTTP_204_NO_CONTENT)
async def delete_rule(service_id: UUID, rule_id: UUID, rules: RuleServiceDependency) -> Response:
    await rules.delete(service_id, rule_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/detections", dependencies=[read])
async def get_detections(
    service_id: UUID, rules: RuleServiceDependency, rule_id: UUID | None = None,
    group_id: UUID | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=2**63 - 1),
) -> list[DetectionResponse]:
    return await rules.history(service_id, limit, offset, rule_id, group_id)


@router.get("/detection-groups", dependencies=[read])
async def get_detection_groups(
    service_id: UUID, rules: RuleServiceDependency, rule_id: UUID | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=2**63 - 1),
) -> list[DetectionGroupResponse]:
    return await rules.groups(service_id, limit, offset, rule_id)
