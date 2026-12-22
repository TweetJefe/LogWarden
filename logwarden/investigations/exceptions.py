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

    def __init__(self, status_code: int, *, provider: str = "OpenRouter"):
        self.status_code = status_code
        super().__init__(f"{provider} request failed (HTTP {status_code})", attempted=True)


class RunDeadlineExceeded(RunLimitExceeded):
    def __init__(self, *, attempted: bool):
        super().__init__("Истёк общий лимит времени анализа OpenRouter.", attempted=attempted)


class RequestLimitExceeded(RunLimitExceeded):
    message: str

    def __init__(self, *, retry: bool):
        self.retry = retry
        action = "Повтор запроса отменён." if retry else "Запрос не отправлен."
        super().__init__(f"{self.message} {action}", attempted=retry)


class AttemptLimitExceeded(RequestLimitExceeded):
    message = "Исчерпан лимит HTTP-попыток для этого запуска."


class OutputTokenLimitExceeded(RequestLimitExceeded):
    message = "Недостаточно выходных токенов в лимите этого запуска."


class CostLimitExceeded(RequestLimitExceeded):
    quota_limited = True
    scope = "investigation"
    message = "Для запроса недостаточно средств в бюджете расследования."


class ProviderCostLimitExceeded(CostLimitExceeded):
    scope = "provider"
    message = "Для запроса недостаточно средств в бюджете подключения."


class DailyCostLimitExceeded(CostLimitExceeded):
    scope = "day"
    message = "Для запроса недостаточно средств в суточном бюджете OpenRouter."


class MonthlyCostLimitExceeded(CostLimitExceeded):
    scope = "month"
    message = "Для запроса недостаточно средств в месячном бюджете OpenRouter."


class InputSizeLimitExceeded(RequestLimitExceeded):
    message = "Запрос превышает оставшийся лимит входных данных для этого запуска."
