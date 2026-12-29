from enum import StrEnum


class GitProviderType(StrEnum):
    GITHUB = "github"
    GITLAB = "gitlab"


class RepositoryVisibility(StrEnum):
    PRIVATE = "private"
    INTERNAL = "internal"
    PUBLIC = "public"


class GitProviderErrorCode(StrEnum):
    UNSUPPORTED_PROVIDER = "unsupported_provider"
    INVALID_CREDENTIALS = "invalid_credentials"
    FORBIDDEN = "forbidden"
    NOT_FOUND = "not_found"
    RATE_LIMITED = "rate_limited"
    TIMEOUT = "timeout"
    UNAVAILABLE = "unavailable"
    INVALID_RESPONSE = "invalid_response"
