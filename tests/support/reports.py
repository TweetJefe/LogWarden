import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock
from uuid import uuid4

from logwarden.evidence.items import GitEvidence
from logwarden.evidence.schemas import EvidenceLine, EvidenceResponse
from logwarden.investigations.agents.contracts import GitAnalysisDraft, RootCauseDraft
from logwarden.investigations.workflow import run_investigation
from logwarden.reports.schemas import ReportDraft

SHA = "b" * 40


def snapshot(messages):
    now = datetime.now(timezone.utc)
    return EvidenceResponse(
        investigation_id=uuid4(), service_name="payments", source_path="app.jsonl",
        window_start=now, window_end=now, created_at=now, matched_count=len(messages),
        lines=[
            EvidenceLine(line_number=i, raw_line=json.dumps({
                "timestamp": now.isoformat(), "service_name": "payments", "level": level,
                "message": msg, "private_metadata": "must-stay-local",
            }))
            for i, (level, msg) in enumerate(messages, 1)
        ],
    )


def draft(number=2):
    return ReportDraft(
        assessment="hypotheses", summary="Сервис сообщает о таймауте.",
        hypotheses=[{"explanation": "Возможна задержка ответа БД.", "confidence": "low",
                     "line_numbers": [number]}],
        next_steps=["Проверить время ответа базы."],
    )


def synthesis(*ids):
    return RootCauseDraft(
        summary="Possible pool issue",
        hypotheses=[dict(explanation="Pool saturation", confidence="low", finding_ids=ids)] if ids else [],
        next_steps=["Check pool usage"],
    )


async def investigate(analyzer, *, git_explanation="Pool settings changed", logs=None):
    evidence = snapshot([("ERROR", "raw message"), ("ERROR", "other message")])
    commit = GitEvidence(commit_sha=SHA, summary="raw subject", committed_at=evidence.window_start)
    git = GitAnalysisDraft(
        summary="Changes found", next_steps=["Check release"],
        hypotheses=[dict(explanation=git_explanation, confidence="low", commit_shas=[SHA])],
    )
    return await run_investigation(
        evidence, AsyncMock(return_value=logs or draft(1)),
        git_evidence=(commit,), git_analyzer=AsyncMock(return_value=git), root_cause_analyzer=analyzer,
    )
