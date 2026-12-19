import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from pydantic import SecretStr

from logwarden.evidence.filters import SENSITIVE
from logwarden.investigations.agents.contracts import (
    AgentStatus,
    Finding,
    RootCauseAnalysis,
    RootCauseDraft,
    RootCauseFinding,
)
from logwarden.investigations.agents.prompts import INVESTIGATOR_V1
from logwarden.investigations.agents.runtime import AGENT_TIMEOUT_SECONDS, run_agent
from logwarden.investigations.exceptions import AttemptLimitExceeded
from logwarden.investigations.state import InvestigationState

logger = logging.getLogger(__name__)
MAX_PAYLOAD_BYTES = 8192
RootCauseAnalyzer = Callable[[str], Awaitable[RootCauseDraft]]


async def analyze_root_cause(payload: str, model_name: str, api_key: SecretStr | None) -> RootCauseDraft:
    return await run_agent(INVESTIGATOR_V1, payload, model_name=model_name, api_key=api_key)


def prepare_findings(state: InvestigationState) -> tuple[str, dict[str, Finding]]:
    entries = []
    selected = {}
    payload = ""
    for index in range(3):
        for result in state.results:
            if result.status != AgentStatus.COMPLETED or index >= len(result.findings):
                continue
            finding = result.findings[index]
            if SENSITIVE.search(finding.explanation):
                continue
            key = f"{result.agent.value}-{index + 1}"
            entry = {
                "id": key, "analyst": result.agent.value,
                "explanation": finding.explanation, "confidence": finding.confidence,
            }
            candidate = json.dumps({"findings": [*entries, entry]}, ensure_ascii=False, separators=(",", ":"))
            if len(candidate.encode("utf-8")) <= MAX_PAYLOAD_BYTES:
                entries.append(entry)
                selected[key] = finding
                payload = candidate
    if len({entry["analyst"] for entry in entries}) < 2:
        return "", {}
    return payload, selected


@dataclass(frozen=True, slots=True)
class InvestigatorAgent:
    analyze: RootCauseAnalyzer

    async def run(self, state: InvestigationState) -> RootCauseAnalysis:
        investigation_id = state.context.investigation_id
        payload, selected = prepare_findings(state)
        if not selected:
            return RootCauseAnalysis(
                investigation_id=investigation_id, status=AgentStatus.SKIPPED,
                summary="Для сопоставления нужны гипотезы хотя бы двух аналитиков.",
            )

        try:
            async with asyncio.timeout(AGENT_TIMEOUT_SECONDS):
                draft = await self.analyze(payload)
            findings = []
            for hypothesis in draft.hypotheses:
                references = dict.fromkeys(
                    ref for key in hypothesis.finding_ids for ref in selected[key].evidence_ids
                )
                findings.append(RootCauseFinding(
                    explanation=hypothesis.explanation, confidence=hypothesis.confidence,
                    evidence_ids=tuple(references),
                ))
            analysis = RootCauseAnalysis(
                investigation_id=investigation_id, status=AgentStatus.COMPLETED,
                summary=draft.summary, findings=tuple(findings), next_steps=draft.next_steps,
            )
            analysis.validate_for(state.context, state.results)
            return analysis
        except AttemptLimitExceeded as exc:
            return RootCauseAnalysis(
                investigation_id=investigation_id,
                status=AgentStatus.FAILED if exc.retry else AgentStatus.SKIPPED, summary=str(exc),
            )
        except Exception as exc:
            logger.warning("Root cause analysis failed for investigation %s (%s)", investigation_id, type(exc).__name__)
            return RootCauseAnalysis(
                investigation_id=investigation_id, status=AgentStatus.FAILED,
                summary="Не удалось получить проверяемый сводный анализ. Выводы аналитиков доступны отдельно.",
            )
