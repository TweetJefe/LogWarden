import re
from enum import StrEnum
from html import escape
from uuid import UUID

from logwarden.reports.models import Report


class ReportFormat(StrEnum):
    MARKDOWN = "markdown"
    JSON = "json"

    @property
    def extension(self) -> str:
        return ".md" if self == self.MARKDOWN else ".json"

    @property
    def media_type(self) -> str:
        return "text/markdown" if self == self.MARKDOWN else "application/json"

    def filename(self, investigation_id: UUID) -> str:
        return f"logwarden-{investigation_id}{self.extension}"


SOURCES = {"investigator": "Возможные причины", "log": "Логи", "git": "Git", "api": "API"}
STATUSES = {"completed": "Анализ завершён", "skipped": "Анализ пропущен", "failed": "Ошибка"}
CONFIDENCE = {"low": "низкая", "medium": "средняя", "high": "высокая"}


def _plain(value: str) -> str:
    line = " ".join(value.split())
    return re.sub(r"([\\`*_{}\[\]()#+!|~$-])", r"\\\1", escape(line, quote=False))


def _markdown(report: Report) -> str:
    context = report.context
    lines = [
        f"# LogWarden · {_plain(context.service_name)}",
        "",
        f"- Расследование · `{context.investigation_id}`",
    ]
    if context.incident_id is not None:
        lines.append(f"- Инцидент · `{context.incident_id}`")
    lines.extend([
        f"- Период · {context.window_start.isoformat()} — {context.window_end.isoformat()}",
        "",
    ])
    if report.assessment == "insufficient_evidence":
        lines.extend(["Недостаточно данных для гипотезы о причине сбоя.", ""])

    for section in report.sections:
        lines.extend([
            f"## {SOURCES[section.source]} · {STATUSES[section.status]}",
            "",
            _plain(section.summary),
            "",
        ])
        for number, finding in enumerate(section.findings, 1):
            references = ", ".join(
                f"`{ref}`" if re.fullmatch(r"[a-zA-Z0-9._:-]+", ref) else _plain(ref)
                for ref in finding.evidence_ids
            )
            lines.extend([
                f"### Гипотеза {number}",
                "",
                _plain(finding.explanation),
                "",
                f"- Уверенность · {CONFIDENCE[finding.confidence]}",
                f"- Доказательства · {references}",
                "",
            ])
    if report.next_steps:
        lines.extend(["## Что проверить дальше", ""])
        lines.extend(f"{i}. {_plain(step)}" for i, step in enumerate(report.next_steps, 1))
    return "\n".join(lines).rstrip() + "\n"


def render_report(report: Report, file_format: ReportFormat) -> bytes:
    if file_format == ReportFormat.JSON:
        return (report.model_dump_json(indent=2) + "\n").encode("utf-8")
    return _markdown(report).encode("utf-8")
