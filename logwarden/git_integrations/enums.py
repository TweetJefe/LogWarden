from enum import StrEnum


class GitProviderType(StrEnum):
    GITHUB = "github"
    GITLAB = "gitlab"


class RepositoryVisibility(StrEnum):
    PRIVATE = "private"
    INTERNAL = "internal"
    PUBLIC = "public"
