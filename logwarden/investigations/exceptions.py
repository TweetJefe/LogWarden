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


class RunLimitExceeded(ReportGenerationError):
    message: str

    def __init__(self, *, retry: bool):
        self.retry = retry
        super().__init__(self.message + (" Повтор запроса отменён." if retry else " Запрос не отправлен."))


class AttemptLimitExceeded(RunLimitExceeded):
    message = "Исчерпан лимит HTTP-попыток к OpenRouter для этого запуска."


class OutputTokenLimitExceeded(RunLimitExceeded):
    message = "Недостаточно выходных токенов в лимите этого запуска."


class InputSizeLimitExceeded(RunLimitExceeded):
    message = "Запрос превышает оставшийся лимит входных данных OpenRouter для этого запуска."
