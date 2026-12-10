from typing_extensions import TypedDict

from logwarden.reports.schemas import ReportDraft, ReportResponse


class PromptLine(TypedDict):
    line_number: int
    timestamp: str
    level: str
    message: str


class InvestigationState(TypedDict, total=False):
    lines: list[PromptLine]
    draft: ReportDraft
    report: ReportResponse
