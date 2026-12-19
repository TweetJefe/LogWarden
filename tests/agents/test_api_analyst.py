import asyncio
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from logwarden.evidence.api import api_error, group_api_errors, normalize_route
from logwarden.evidence.items import ApiEvidence
from logwarden.investigations.agents.api_analyst import (
    MAX_API_PAYLOAD_BYTES,
    MAX_GROUPS,
    ApiAnalystAgent,
    prepare_api_payload,
)
from logwarden.investigations.agents.contracts import (
    AgentInput,
    AgentStatus,
    Analyst,
    ApiAnalysisDraft,
    ApiHypothesis,
    InvestigationContext,
)
from logwarden.investigations.exceptions import ReportGenerationError
from logwarden.logs.schemas import LogEntry

NOW = datetime(2026, 1, 2, tzinfo=UTC)
pytestmark = pytest.mark.anyio


def row(number=1, **changes):
    values = dict(
        request_id=f"line-{number}", line_number=number, timestamp=NOW,
        method="GET", route="/orders/{id}", status_code=500,
    )
    return ApiEvidence(**{**values, **changes})


def agent_input(*items, agent=Analyst.API):
    return AgentInput(
        context=InvestigationContext(
            investigation_id=uuid4(), incident_id=uuid4(), service_name="private-service",
            window_start=NOW - timedelta(minutes=5), window_end=NOW + timedelta(minutes=5),
        ),
        agent=agent, evidence=items,
    )


def draft(*lines):
    return ApiAnalysisDraft(
        summary="Requests failed",
        hypotheses=[ApiHypothesis(
            explanation="Check order handling", confidence="low", line_numbers=lines,
        )] if lines else [],
        next_steps=["Check upstream metrics"],
    )


@pytest.mark.parametrize("route,expected", [
    ("/", "/"),
    ("/v1/orders/123?email=user@example.com", "/v1/orders/{id}"),
    ("/products/{sku}/#anchor", "/products/{sku}"),
    (f"/orders/{uuid4()}", "/orders/{id}"),
    ("/orders/" + "a" * 60, "/orders/{id}"),
    ("https://example.test/a", None),
    ("//other-host/orders", None),
    ("/orders/../data", None),
    ("/orders/%3Fdata", None),
    ("/reset/token/abc", None),
    ("/user/person@example.com", None),
])
def test_route_normalization(route, expected):
    assert normalize_route(route) == expected


@pytest.mark.parametrize("changes", [
    {"method": None}, {"method": ["GET"]}, {"method": "unknown"}, {"route": 3},
    {"route": None}, {"status_code": "bad"}, {"status_code": 302}, {"message": "password=private"},
])
def test_optional_or_filtered_fields_do_not_break_logging(changes):
    fields = dict(timestamp=NOW, service_name="orders", level="INFO", method="GET",
                  route="/orders", status_code=500, message="Request finished")
    entry = LogEntry.model_validate({**fields, **changes})
    assert api_error(entry, 1) is None


def test_error_reference_uses_snapshot_line_and_no_client_identifiers():
    entry = LogEntry(
        timestamp=NOW, service_name="orders", level="INFO", method=" get ", route="/orders/22?debug=private",
        status_code="404", message="Not found", trace_id="private-trace", request_id="private-request",
    )
    item = api_error(entry, 19)
    assert item.reference == "api:line-19" and item.method == "GET"
    assert item.route == "/orders/{id}" and item.status_code == 404
    assert "private" not in item.model_dump_json()


def test_grouping_keeps_methods_routes_and_status_codes_distinct():
    groups = group_api_errors([
        row(1, status_code=404), row(2, status_code=404), row(3), row(4, method="POST"),
        row(5, route="/billing"), row(6, status_code=503), row(7, method="POST"),
    ])
    assert [[item.line_number for item in group] for group in groups] == [[4, 7], [5], [3], [6], [1, 2]]


async def test_only_aggregates_and_bounded_examples_are_sent():
    data = agent_input(*[
        row(i, request_id=f"private-{i}", timestamp=NOW + timedelta(seconds=i)) for i in [8, 6, 3, 5]
    ])
    analyze = AsyncMock(return_value=draft(6, 3, 6))
    result = await ApiAnalystAgent(analyze).run(data)
    analyze.assert_awaited_once()
    payload = analyze.await_args.args[0]
    assert "private" not in payload
    assert json.loads(payload) == {"http_errors": [{
        "method": "GET", "route": "/orders/{id}", "status_code": 500, "count": 4,
        "first_seen": (NOW + timedelta(seconds=3)).isoformat(),
        "last_seen": (NOW + timedelta(seconds=8)).isoformat(),
        "line_numbers": [3, 5, 6],
    }]}
    assert result.investigation_id == data.context.investigation_id and result.agent == Analyst.API
    assert result.status == AgentStatus.COMPLETED
    assert result.findings[0].evidence_ids == ("api:private-6", "api:private-3")
    result.validate_for(data)


@pytest.mark.parametrize("unavailable", [4, 999])
async def test_unseen_example_invalidates_all_findings(unavailable):
    analyze = AsyncMock(return_value=draft(1, unavailable))
    data = agent_input(row(1), row(2), row(3), row(4))
    result = await ApiAnalystAgent(analyze).run(data)
    assert result.status == AgentStatus.FAILED and not result.findings


async def test_no_eligible_rows_skips_request():
    data = agent_input(
        row(1, status_code=200), row(2, route="/token/hidden"),
        row(3, timestamp=NOW - timedelta(minutes=6)), row(4, route="/orders/999"),
    )
    analyze = AsyncMock()
    result = await ApiAnalystAgent(analyze).run(data)
    assert result.status == AgentStatus.SKIPPED
    analyze.assert_not_awaited()
    with pytest.raises(ValueError, match="API analyst"):
        await ApiAnalystAgent(analyze).run(agent_input(agent=Analyst.GIT))


@pytest.mark.parametrize("long", [False, True])
def test_model_input_respects_group_count_and_exact_json_budget(long):
    suffix = ("/" + "catalog-" * 7) * 7 if long else ""
    payload, refs = prepare_api_payload(agent_input(*[
        row(i, route=f"/example-{i}{suffix}") for i in range(1, 42)
    ]))
    groups = json.loads(payload)["http_errors"]
    assert len(payload.encode("utf-8")) <= MAX_API_PAYLOAD_BYTES
    assert len(groups) == len(refs)
    if long:
        assert 0 < len(groups) < MAX_GROUPS
    else:
        assert len(groups) == MAX_GROUPS


@pytest.mark.parametrize("error", [ReportGenerationError("private response"), TimeoutError()])
async def test_failure_does_not_expose_provider_response(error):
    result = await ApiAnalystAgent(AsyncMock(side_effect=error)).run(agent_input(row()))
    assert result.status == AgentStatus.FAILED and "private" not in result.summary


async def test_cancellation_propagates():
    with pytest.raises(asyncio.CancelledError):
        await ApiAnalystAgent(AsyncMock(side_effect=asyncio.CancelledError)).run(agent_input(row()))


def test_unsupported_claims_are_rejected():
    with pytest.raises(ValidationError):
        ApiHypothesis(explanation="Failure", confidence="high", line_numbers=[1])
    with pytest.raises(ValidationError):
        ApiHypothesis(explanation="Failure", confidence="low", line_numbers=[])


def test_different_requests_cannot_claim_the_same_log_line():
    with pytest.raises(ValidationError, match="Duplicate API source line"):
        agent_input(row(1), row(1, request_id="other"))
