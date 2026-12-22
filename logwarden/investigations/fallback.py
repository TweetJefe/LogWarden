from collections import Counter

from logwarden.evidence.items import LogEvidence
from logwarden.investigations.agents.contracts import AgentInput, AgentResult, AgentStatus, Analyst
from logwarden.investigations.exceptions import CostLimitExceeded, ProviderQuotaError
from logwarden.investigations.investigation_status import FallbackReason
from logwarden.logs.enums import LogLevel

REASONS = {
    FallbackReason.INVESTIGATION_BUDGET: "Insufficient investigation budget.",
    FallbackReason.CONNECTION_BUDGET: "Insufficient connection budget.",
    FallbackReason.DAILY_BUDGET: "Insufficient daily budget.",
    FallbackReason.MONTHLY_BUDGET: "Insufficient monthly budget.",
    FallbackReason.PROVIDER_CREDITS: "OpenRouter reported insufficient credits (HTTP 402).",
    FallbackReason.PROVIDER_RATE_LIMIT: "OpenRouter reported a rate or quota limit (HTTP 429).",
}


def fallback_reason(error: CostLimitExceeded | ProviderQuotaError) -> FallbackReason:
    if isinstance(error, ProviderQuotaError):
        return {402: FallbackReason.PROVIDER_CREDITS, 429: FallbackReason.PROVIDER_RATE_LIMIT}[error.status_code]
    return {
        "investigation": FallbackReason.INVESTIGATION_BUDGET,
        "provider": FallbackReason.CONNECTION_BUDGET,
        "day": FallbackReason.DAILY_BUDGET,
        "month": FallbackReason.MONTHLY_BUDGET,
    }[error.scope]


def local_analysis(data: AgentInput, reason: FallbackReason) -> AgentResult:
    rows = [item for item in data.evidence if isinstance(item, LogEvidence)]
    errors = [row for row in rows if row.level in (LogLevel.ERROR, LogLevel.CRITICAL)]
    failures = [row for row in rows if row.status_code is not None and row.status_code >= 500]
    summary = [
        "Local analysis without AI.", REASONS[reason],
        f"The sample contains {len(rows)} lines, including {len(errors)} ERROR or CRITICAL entries.",
    ]
    if failures:
        counts = Counter(row.status_code for row in failures)
        summary.append("Server errors — " + ", ".join(f"HTTP {code} × {n}" for code, n in counts.most_common()) + ".")
    references = list(dict.fromkeys(row.line_number for row in failures + errors))
    steps = []
    if references:
        numbers = ", ".join(str(n) for n in references[:5])
        steps.append(f"Check snapshot lines {numbers} and nearby entries around the incident time.")
    else:
        steps.append("Check the time window and whether the service logs are complete.")
    steps.append("Compare the incident time with service changes and the availability of its dependencies.")
    return AgentResult(
        investigation_id=data.context.investigation_id, agent=Analyst.LOG, status=AgentStatus.COMPLETED,
        summary=" ".join(summary), next_steps=tuple(steps),
    )
