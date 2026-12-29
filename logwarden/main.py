from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError

from logwarden.api.router import api_router
from logwarden.auth.exception_handlers import (
    invalid_credentials_handler,
    invalid_token_handler,
    login_rate_limit_handler,
    permission_denied_handler,
    session_not_found_handler,
    validation_error_handler,
)
from logwarden.auth.exceptions import (
    InvalidCredentialsError,
    InvalidTokenError,
    LoginRateLimitError,
    PermissionDeniedError,
    SessionNotFoundError,
)
from logwarden.detection.exception_handlers import missing_rule_filter_handler, rule_not_found_handler
from logwarden.detection.exceptions import MissingRuleFilterError, RuleNotFoundError
from logwarden.evidence.exception_handlers import evidence_conflict_handler, evidence_not_found_handler
from logwarden.evidence.exceptions import EvidenceConflictError, EvidenceNotFoundError
from logwarden.git_integrations.exception_handlers import (
    git_connection_conflict_handler,
    git_connection_not_found_handler,
    git_credential_handler,
)
from logwarden.git_integrations.exceptions import (
    GitConnectionConflictError, GitConnectionNotFoundError, GitCredentialError,
)
from logwarden.incidents.exception_handlers import (
    incident_conflict_handler,
    incident_not_found_handler,
)
from logwarden.incidents.exceptions import IncidentConflictError, IncidentNotFoundError
from logwarden.investigations.exception_handlers import (
    investigation_conflict_handler,
    investigation_not_found_handler,
)
from logwarden.investigations.exceptions import (
    InvestigationConflictError,
    InvestigationNotFoundError,
    ReportNotFoundError,
)
from logwarden.model_profiles.exception_handlers import profile_conflict_handler, profile_not_found_handler
from logwarden.model_profiles.exceptions import ProfileConflictError, ProfileNotFoundError
from logwarden.providers.exception_handlers import (
    invalid_provider_handler,
    provider_conflict_handler,
    provider_not_found_handler,
    provider_secret_handler,
)
from logwarden.providers.exceptions import InvalidProviderError, ProviderConflictError, ProviderNotFoundError
from logwarden.providers.secrets import ProviderSecretError
from logwarden.services.exception_handlers import (
    invalid_log_path_handler,
    service_conflict_handler,
    service_not_found_handler,
)
from logwarden.services.exceptions import InvalidLogPathError, ServiceConflictError, ServiceNotFoundError
from logwarden.users.exception_handlers import (
    last_active_admin_handler,
    username_taken_handler,
    user_not_found_handler,
)
from logwarden.users.exceptions import LastActiveAdminError, UsernameTakenError, UserNotFoundError

app = FastAPI()

app.add_exception_handler(InvalidCredentialsError, invalid_credentials_handler)
app.add_exception_handler(InvalidTokenError, invalid_token_handler)
app.add_exception_handler(LoginRateLimitError, login_rate_limit_handler)
app.add_exception_handler(PermissionDeniedError, permission_denied_handler)
app.add_exception_handler(SessionNotFoundError, session_not_found_handler)
app.add_exception_handler(RequestValidationError, validation_error_handler)

app.add_exception_handler(EvidenceNotFoundError, evidence_not_found_handler)
app.add_exception_handler(EvidenceConflictError, evidence_conflict_handler)

app.add_exception_handler(IncidentNotFoundError, incident_not_found_handler)
app.add_exception_handler(IncidentConflictError, incident_conflict_handler)
app.add_exception_handler(InvestigationNotFoundError, investigation_not_found_handler)
app.add_exception_handler(ReportNotFoundError, investigation_not_found_handler)
app.add_exception_handler(InvestigationConflictError, investigation_conflict_handler)

app.add_exception_handler(LastActiveAdminError, last_active_admin_handler)
app.add_exception_handler(UserNotFoundError, user_not_found_handler)
app.add_exception_handler(UsernameTakenError, username_taken_handler)

app.add_exception_handler(InvalidLogPathError, invalid_log_path_handler)
app.add_exception_handler(ServiceNotFoundError, service_not_found_handler)
app.add_exception_handler(ServiceConflictError, service_conflict_handler)

app.add_exception_handler(RuleNotFoundError, rule_not_found_handler)
app.add_exception_handler(MissingRuleFilterError, missing_rule_filter_handler)

app.add_exception_handler(GitConnectionNotFoundError, git_connection_not_found_handler)
app.add_exception_handler(GitConnectionConflictError, git_connection_conflict_handler)
app.add_exception_handler(GitCredentialError, git_credential_handler)

app.add_exception_handler(ProviderNotFoundError, provider_not_found_handler)
app.add_exception_handler(ProviderConflictError, provider_conflict_handler)
app.add_exception_handler(InvalidProviderError, invalid_provider_handler)
app.add_exception_handler(ProviderSecretError, provider_secret_handler)

app.add_exception_handler(ProfileNotFoundError, profile_not_found_handler)
app.add_exception_handler(ProfileConflictError, profile_conflict_handler)

app.include_router(api_router)
