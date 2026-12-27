from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from logwarden.desktop.app import Desktop
from logwarden.investigations.agents.contracts import AgentResult, AgentStatus, Analyst, Finding
from logwarden.investigations.schemas import InvestigationDetail
from logwarden.investigations.workflow import run_investigation
from logwarden.reports.agent import ReportWriterAgent
from logwarden.reports.export import ReportFormat, render_report
from logwarden.reports.models import Report
from tests.support.reports import SHA, draft, investigate, snapshot, synthesis

pytestmark = pytest.mark.anyio


async def test_markdown_preserves_references_without_copying_raw_data():
    state = await investigate(AsyncMock(return_value=synthesis("log-1", "git-1")))
    report = state.final_report
    markdown = render_report(report, ReportFormat.MARKDOWN).decode("utf-8")
    assert markdown.startswith("# LogWarden · payments")
    assert str(state.context.investigation_id) in markdown
    assert "Incident ·" not in markdown
    assert state.context.window_start.isoformat() in markdown
    assert "`log:1`" in markdown and f"`git:{SHA}`" in markdown
    assert "Confidence · low" in markdown
    assert markdown.index("Possible causes") < markdown.index("## Logs") < markdown.index("## Git")
    assert all(markdown.count(step) == 1 for step in report.next_steps)
    for file_format in ReportFormat:
        body = render_report(report, file_format).decode("utf-8")
        for excluded in ("raw subject", "raw message", "app.jsonl", "must-stay-local"):
            assert excluded not in body


async def test_export_is_repeatable_and_keeps_structured_json():
    state = await investigate(AsyncMock(side_effect=RuntimeError("private provider details")))
    report = state.final_report
    raw = render_report(report, ReportFormat.JSON)
    assert raw == render_report(report, ReportFormat.JSON)
    assert Report.model_validate_json(raw) == report
    markdown = render_report(report, ReportFormat.MARKDOWN).decode("utf-8")
    assert "Possible causes · Failed" in markdown
    assert "private provider details" not in markdown


async def test_insufficient_evidence_exports_reason_and_guidance():
    incident_id = uuid4()
    state = await run_investigation(snapshot([]), AsyncMock(), incident_id=incident_id)
    markdown = render_report(state.final_report, ReportFormat.MARKDOWN).decode("utf-8")
    assert str(incident_id) in markdown
    assert "Insufficient evidence" in markdown and "Logs · Analysis skipped" in markdown
    assert "### Hypothesis" not in markdown
    assert state.report.next_steps[0] in markdown


async def test_untrusted_text_cannot_insert_headings_images_or_html():
    result = draft(1)
    result.summary = "First line\n# Fake heading\n![image](https://example.org/a)"
    result.hypotheses[0].explanation = "<img src=x> & **bold**"
    result.next_steps = ["```\n## Extra section"]
    state = await run_investigation(snapshot([("ERROR", "timeout")]), AsyncMock(return_value=result))
    markdown = render_report(state.final_report, ReportFormat.MARKDOWN).decode()
    assert r"\# Fake heading" in markdown and r"\#\# Extra section" in markdown
    assert not any(line.startswith(("# Fake heading", "## Extra section")) for line in markdown.splitlines())
    assert "![image](" not in markdown and "<img" not in markdown and "```" not in markdown
    assert "&lt;img src=x&gt;" in markdown
    restored = Report.model_validate_json(render_report(state.final_report, ReportFormat.JSON))
    assert restored.sections[0].summary == result.summary


async def test_report_availability_checks_status_and_identity():
    incident_id = uuid4()
    state = await run_investigation(snapshot([]), AsyncMock(), incident_id=incident_id)
    detail = InvestigationDetail(
        id=state.context.investigation_id, incident_id=incident_id, status="completed",
        created_at=state.context.window_start, queued_at=None, started_at=None, finished_at=None,
        model_provider="openrouter", model_name="vendor/model", error_message=None,
        result={"errors": [], "analyzed_lines": 0, "final_report": state.final_report},
    )
    assert detail.exportable_report == state.final_report
    for changes in ({"id": uuid4()}, {"incident_id": uuid4()}, {"status": "failed"}, {"result": None}):
        assert detail.model_copy(update=changes).exportable_report is None
    detail.result.final_report = None
    assert detail.exportable_report is None


async def test_desktop_save_cancel_wrong_extension_and_write_failure(desktop_root, monkeypatch, tmp_path):
    state = await run_investigation(snapshot([]), AsyncMock())
    ui = Desktop(desktop_root)
    report = state.final_report
    dialog = "logwarden.desktop.app.filedialog.asksaveasfilename"
    try:
        for answer in ("", str(tmp_path / "report.txt")):
            monkeypatch.setattr(dialog, lambda **kwargs: answer)
            ui.save_report(report, ReportFormat.JSON)
        assert not list(tmp_path.iterdir())
        target = tmp_path / "report.json"
        target.write_bytes(b"existing")
        monkeypatch.setattr(dialog, lambda **kwargs: str(target))

        def fail_replace(self, destination):
            raise PermissionError

        with monkeypatch.context() as patch:
            patch.setattr(Path, "replace", fail_replace)
            ui.save_report(report, ReportFormat.JSON)
        assert "Could not save" in ui.notice.get()
        assert target.read_bytes() == b"existing"
        assert list(tmp_path.iterdir()) == [target]
    finally:
        ui.close()


async def test_report_supports_code_alongside_all_other_analysts():
    state = await investigate(AsyncMock(return_value=synthesis("log-1", "git-1")))
    reference = f"code:{SHA}:2:17"
    code = AgentResult(
        investigation_id=state.context.investigation_id, agent=Analyst.CODE, status=AgentStatus.COMPLETED,
        summary="Pool wait has no deadline.",
        findings=[Finding(explanation="The wait may block checkout.", confidence="low", evidence_ids=[reference])],
    )
    api = AgentResult(
        investigation_id=state.context.investigation_id, agent=Analyst.API, status=AgentStatus.SKIPPED,
        summary="No HTTP errors.",
    )
    report = ReportWriterAgent.run(state.context, (*state.results, api, code), state.root_cause_analysis)
    assert len(report.sections) == 5
    assert Report.model_validate_json(render_report(report, ReportFormat.JSON)) == report
    markdown = render_report(report, ReportFormat.MARKDOWN).decode("utf-8")
    assert "## Code" in markdown and f"`{reference}`" in markdown
