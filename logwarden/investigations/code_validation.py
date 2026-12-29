from typing import TYPE_CHECKING

from logwarden.evidence.code import CONTEXT_RADIUS, MAX_LOCATIONS, CodeContext, CodeLocation, frame_hint, source_window
from logwarden.evidence.git_diff import source_path
from logwarden.evidence.items import CodeEvidence
from logwarden.evidence.schemas import EvidenceResponse
from logwarden.evidence.stack_trace import StackTrace, stack_trace
from logwarden.investigations.agents.contracts import AgentStatus, Analyst
from logwarden.logs.schemas import LogEntry
from logwarden.reports.agent import report_section
from logwarden.reports.models import Report

if TYPE_CHECKING:
    from logwarden.investigations.schemas import InvestigationResult


def valid_location(location: CodeLocation) -> bool:
    return bool(
        location.log_line_numbers and min(location.log_line_numbers) > 0
        and source_path(location.path.encode("utf-8"))
        and 1 <= location.start_line <= location.line_number <= location.end_line
        and location.line_number - location.start_line <= CONTEXT_RADIUS
        and location.end_line - location.line_number <= CONTEXT_RADIUS
    )


def valid_preview(location: CodeLocation) -> bool:
    lines = location.preview
    return bool(
        lines and valid_location(location)
        and len(lines) == location.end_line - location.start_line + 1
        and source_window(list(lines), 1, len(lines)) == lines
    )


def _matches_frames(location: CodeLocation, traces: dict[int, StackTrace]) -> bool:
    for number in location.log_line_numbers:
        trace = traces.get(number)
        if trace is None or not any(
            frame.line_number == location.line_number
            and (hint := frame_hint(frame, trace.language))
            and (location.path == hint or location.path.endswith("/" + hint))
            for frame in trace.frames
        ):
            return False
    return True


def verified_context(snapshot: EvidenceResponse, code: CodeContext | None) -> CodeContext | None:
    git = snapshot.git_context
    incident_at = snapshot.window_start + (snapshot.window_end - snapshot.window_start) / 2
    if (
        not code or code.status != "available" or not git or not git.git_repository or not git.deployment
        or code.commit_sha != git.deployment.commit_sha or code.deployed_at != git.deployment.deployed_at
        or code.deployed_at > incident_at
    ):
        return None

    locations = code.locations[:MAX_LOCATIONS]
    numbers = {n for location in locations if location.preview for n in location.log_line_numbers}
    traces = {}
    start = max(snapshot.window_start, code.deployed_at)
    for line in snapshot.lines:
        if line.line_number not in numbers:
            continue
        entry = LogEntry.model_validate_json(line.raw_line)
        if entry.service_name != snapshot.service_name or not start <= entry.timestamp <= snapshot.window_end:
            continue
        trace = stack_trace(entry, line.line_number)
        if trace:
            traces[line.line_number] = trace
    checked = tuple(
        location if valid_preview(location) and _matches_frames(location, traces)
        else location.model_copy(update={"preview": ()})
        for location in locations
    )
    return code.model_copy(update={"locations": checked})


def _matches_row(row: CodeEvidence, code: CodeContext, traces: dict[int, StackTrace]) -> bool:
    if row.commit_sha != code.commit_sha or row.snippet_id > min(len(code.locations), MAX_LOCATIONS):
        return False
    location = code.locations[row.snippet_id - 1]
    return (
        row.path == location.path and valid_location(location)
        and location.start_line <= row.line_number <= location.end_line
        and _matches_frames(location, traces)
    )


def valid_report_sources(result: "InvestigationResult", report: Report) -> bool:
    sections = {section.source: section for section in report.sections}
    section = sections.get(Analyst.CODE)
    references = {ref for finding in section.findings for ref in finding.evidence_ids} if section else set()
    for item in report.sections:
        if item.source == Analyst.CODE:
            continue
        cited = {ref for finding in item.findings for ref in finding.evidence_ids if ref.startswith("code:")}
        if cited and (item.source != "investigator" or not cited <= references):
            return False

    analysis = result.code_analysis
    if not references:
        return not result.verified_code_evidence and not (analysis and analysis.findings)

    synthesis = result.root_cause_analysis
    if synthesis and synthesis.investigation_id != report.context.investigation_id:
        return False
    if sections.get("investigator") != (report_section(synthesis) if synthesis else None):
        return False
    code = result.code_context
    revision = result.git_revision
    incident_at = report.context.window_start + (report.context.window_end - report.context.window_start) / 2
    if (
        not analysis or analysis.agent != Analyst.CODE or analysis.status != AgentStatus.COMPLETED
        or analysis.investigation_id != report.context.investigation_id
        or not code or code.status != "available" or code.deployed_at > incident_at
        or not revision or revision.status != "verified"
        or revision.commit_sha != code.commit_sha or revision.deployed_at != code.deployed_at
        or report_section(analysis) != section
    ):
        return False
    traces = {trace.log_line_number: trace for trace in result.stack_traces}
    rows = result.verified_code_evidence
    if rows is None:
        return references <= {
            f"code:{code.commit_sha}:{index}:{number}"
            for index, location in enumerate(code.locations[:MAX_LOCATIONS], 1)
            if valid_location(location) and _matches_frames(location, traces)
            for number in range(location.start_line, location.end_line + 1)
        }
    return (
        len(rows) == len(references) and {row.reference for row in rows} == references
        and all(_matches_row(row, code, traces) for row in rows)
    )
