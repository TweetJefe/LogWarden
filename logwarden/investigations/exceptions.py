from uuid import UUID


class InvestigationNotFoundError(Exception):
    def __init__(self, investigation_id: UUID):
        self.investigation_id = investigation_id
        super().__init__("Investigation not found")


class InvestigationConflictError(Exception):
    def __init__(self, investigation_id: UUID):
        self.investigation_id = investigation_id
        super().__init__("Only pending investigations without a start request can be changed or deleted")


class ReportNotFoundError(Exception):
    def __init__(self, investigation_id: UUID):
        self.investigation_id = investigation_id
        super().__init__("Final report not available")


class ReportGenerationError(Exception):
    pass


class ProviderUnavailableError(ReportGenerationError):
    def __init__(self, message: str, reason: str):
        self.reason = reason
        super().__init__(message)


class RunLimitExceeded(ReportGenerationError):
    quota_limited = False

    def __init__(self, message: str, *, attempted: bool):
        self.attempted = attempted
        super().__init__(message)


class ProviderQuotaError(RunLimitExceeded):
    quota_limited = True

    def __init__(self, status_code: int, *, provider: str = "OpenRouter", allow_model_switch: bool = True):
        self.allow_model_switch = allow_model_switch
        self.status_code = status_code
        super().__init__(f"{provider} request failed (HTTP {status_code})", attempted=True)


class RunDeadlineExceeded(RunLimitExceeded):
    def __init__(self, *, attempted: bool):
        super().__init__("The OpenRouter analysis time limit was reached.", attempted=attempted)


class RequestLimitExceeded(RunLimitExceeded):
    message: str

    def __init__(self, *, retry: bool):
        self.retry = retry
        action = "Retry cancelled." if retry else "Request not sent."
        super().__init__(f"{self.message} {action}", attempted=retry)


class AttemptLimitExceeded(RequestLimitExceeded):
    message = "The HTTP attempt limit for this run has been reached."


class OutputTokenLimitExceeded(RequestLimitExceeded):
    message = "Not enough output tokens remain for this run."


class CostLimitExceeded(RequestLimitExceeded):
    quota_limited = True
    scope = "investigation"
    message = "The remaining investigation budget cannot cover this request."


class ProviderCostLimitExceeded(CostLimitExceeded):
    scope = "provider"
    message = "The remaining connection budget cannot cover this request."


class DailyCostLimitExceeded(CostLimitExceeded):
    scope = "day"
    message = "The remaining daily OpenRouter budget cannot cover this request."


class MonthlyCostLimitExceeded(CostLimitExceeded):
    scope = "month"
    message = "The remaining monthly OpenRouter budget cannot cover this request."


class InputSizeLimitExceeded(RequestLimitExceeded):
    message = "The request exceeds the remaining input limit for this run."
