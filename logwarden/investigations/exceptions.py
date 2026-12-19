from uuid import UUID


class InvestigationNotFoundError(Exception):
    def __init__(self, investigation_id: UUID):
        self.investigation_id = investigation_id
        super().__init__("Investigation not found")


class InvestigationConflictError(Exception):
    def __init__(self, investigation_id: UUID):
        self.investigation_id = investigation_id
        super().__init__("Only pending investigations without a start request can be changed or deleted")


class ReportGenerationError(Exception):
    pass
