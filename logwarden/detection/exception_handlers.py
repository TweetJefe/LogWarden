from fastapi import Request
from fastapi.responses import JSONResponse

from logwarden.detection.exceptions import MissingRuleFilterError, RuleNotFoundError


async def rule_not_found_handler(request: Request, exc: RuleNotFoundError) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": "Detection rule not found"})


async def missing_rule_filter_handler(request: Request, exc: MissingRuleFilterError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": "Provide level or status_code"})
