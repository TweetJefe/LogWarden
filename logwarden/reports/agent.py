from logwarden.investigations.agents.contracts import (
    AgentResult,
    AgentStatus,
    Analyst,
    InvestigationContext,
    RootCauseAnalysis,
)
from logwarden.reports.models import Report, ReportFinding, ReportSection


def report_section(item: AgentResult | RootCauseAnalysis) -> ReportSection:
    return ReportSection(
        source=item.agent if isinstance(item, AgentResult) else "investigator",
        status=item.status,
        summary=item.summary,
        findings=tuple(
            ReportFinding(
                explanation=finding.explanation, confidence=finding.confidence,
                evidence_ids=tuple(dict.fromkeys(finding.evidence_ids)),
            )
            for finding in item.findings
        ),
    )


class ReportWriterAgent:
    @staticmethod
    def run(
        context: InvestigationContext,
        results: tuple[AgentResult, ...],
        synthesis: RootCauseAnalysis | None,
    ) -> Report:
        by_agent = {item.agent: item for item in results}
        ordered: list[AgentResult | RootCauseAnalysis] = []
        if synthesis is not None:
            ordered.append(synthesis)
        ordered.extend(by_agent[source] for source in Analyst if source in by_agent)
        ordered.sort(key=lambda item: item.status != AgentStatus.COMPLETED)

        sections = []
        steps = {}
        for item in ordered:
            sections.append(report_section(item))
            if item.status != AgentStatus.FAILED:
                for step in item.next_steps:
                    steps.setdefault(" ".join(step.casefold().split()), step)

        return Report(
            context=context,
            assessment="hypotheses" if any(section.findings for section in sections) else "insufficient_evidence",
            sections=tuple(sections), next_steps=tuple(steps.values()),
        )
