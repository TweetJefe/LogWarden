from collections import Counter

from logwarden.evidence.items import LogEvidence
from logwarden.investigations.agents.contracts import AgentInput, AgentResult, AgentStatus, Analyst
from logwarden.investigations.exceptions import CostLimitExceeded, ProviderQuotaError
from logwarden.investigations.investigation_status import FallbackReason
from logwarden.logs.enums import LogLevel

REASONS = {
    FallbackReason.INVESTIGATION_BUDGET: "Недостаточно бюджета расследования.",
    FallbackReason.CONNECTION_BUDGET: "Недостаточно бюджета подключения.",
    FallbackReason.DAILY_BUDGET: "Недостаточно суточного бюджета.",
    FallbackReason.MONTHLY_BUDGET: "Недостаточно месячного бюджета.",
    FallbackReason.PROVIDER_CREDITS: "OpenRouter сообщил о нехватке средств (HTTP 402).",
    FallbackReason.PROVIDER_RATE_LIMIT: "OpenRouter ограничил частоту запросов или квоту (HTTP 429).",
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
        "Локальный анализ без ИИ.", REASONS[reason],
        f"В выборке из {len(rows)} строк найдено {len(errors)} записей ERROR или CRITICAL.",
    ]
    if failures:
        counts = Counter(row.status_code for row in failures)
        summary.append("Серверные ошибки — " + ", ".join(f"HTTP {code} × {n}" for code, n in counts.most_common()) + ".")
    references = list(dict.fromkeys(row.line_number for row in failures + errors))
    steps = []
    if references:
        numbers = ", ".join(str(n) for n in references[:5])
        steps.append(f"Проверьте строки снимка {numbers} и соседние записи по времени сбоя.")
    else:
        steps.append("Проверьте временное окно и полноту логов сервиса.")
    steps.append("Сопоставьте время сбоя с изменениями сервиса и доступностью его зависимостей.")
    return AgentResult(
        investigation_id=data.context.investigation_id, agent=Analyst.LOG, status=AgentStatus.COMPLETED,
        summary=" ".join(summary), next_steps=tuple(steps),
    )
