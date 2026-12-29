import json
import logging
from datetime import UTC, datetime
from uuid import UUID

from logwarden.auth.limits import LoginScope
from logwarden.auth.permissions import Permission

logger = logging.getLogger("uvicorn.error.logwarden.auth")


def audit(
    event: str,
    *,
    user_id: UUID | None = None,
    target_user_id: UUID | None = None,
    provider_id: UUID | None = None,
    git_connection_id: UUID | None = None,
    profile_id: UUID | None = None,
    scope: LoginScope | None = None,
    permission: Permission | None = None,
    warning: bool = False,
) -> None:
    record = {
        "timestamp": datetime.now(UTC).isoformat(),
        "event": event,
    }
    if user_id is not None:
        record["user_id"] = str(user_id)
    if target_user_id is not None:
        record["target_user_id"] = str(target_user_id)
    if provider_id is not None:
        record["provider_id"] = str(provider_id)
    if permission is not None:
        record["permission"] = permission.value
    if git_connection_id is not None:
        record["git_connection_id"] = str(git_connection_id)
    if profile_id is not None:
        record["profile_id"] = str(profile_id)
    if scope is not None:
        record["source_tag"] = scope.source.hex()[:16]
        record["account_tag"] = scope.account.hex()[:16]
    logger.log(logging.WARNING if warning else logging.INFO, json.dumps(record, separators=(",", ":")))
