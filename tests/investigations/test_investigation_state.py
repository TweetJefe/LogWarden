from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError

from logwarden.evidence.items import ApiEvidence, CodeEvidence, GitEvidence, LogEvidence
from logwarden.investigations.agents.contracts import (
    AgentInput,
    AgentResult,
    AgentStatus,
    Analyst,
    Finding,
    InvestigationContext,
)
from logwarden.investigations.state import InvestigationState, merge_results

NOW = datetime(2026, 1, 1, tzinfo=UTC)
LOG = LogEvidence(line_number=17, timestamp=NOW, level="ERROR", message="Database timeout")
GIT = GitEvidence(commit_sha="a" * 40, summary="Adjust connection pool")
CODE = CodeEvidence(commit_sha=GIT.commit_sha, path="src/db.py", snippet_id=1, line_number=12)
API = ApiEvidence(request_id="r-17", timestamp=NOW, method="POST", route="/payments", status_code=500)


@pytest.fixture
def context():
    return InvestigationContext(
        investigation_id=uuid4(), incident_id=uuid4(), service_name="payments",
        window_start=NOW - timedelta(minutes=5), window_end=NOW + timedelta(minutes=5),
    )


def result_for(context, agent, reference):
    return AgentResult(
        investigation_id=context.investigation_id, agent=agent, status=AgentStatus.COMPLETED,
        summary="Possible upstream issue",
        findings=(Finding(explanation="Check latency", confidence="low", evidence_ids=(reference,)),),
        next_steps=("Check request timings",),
    )


def test_agent_inputs_are_scoped_and_serializable(context):
    state = InvestigationState(context=context, evidence=(LOG, GIT, API, CODE))
    for analyst, item, ref in [
        (Analyst.LOG, LOG, "log:17"),
        (Analyst.GIT, GIT, "git:" + "a" * 40),
        (Analyst.API, API, "api:r-17"),
        (Analyst.CODE, CODE, f"code:{GIT.commit_sha}:1:12"),
    ]:
        data = state.for_agent(analyst)
        assert data.context == context and data.evidence == (item,)
        assert item.reference == ref
        assert AgentInput.model_validate_json(data.model_dump_json()) == data
    with pytest.raises(ValidationError, match="frozen"):
        state.for_agent(Analyst.LOG).evidence[0].message = "Changed"


def test_rejects_reversed_window_and_unknown_fields(context):
    with pytest.raises(ValidationError, match="window"):
        InvestigationContext.model_validate({**context.model_dump(), "window_end": NOW - timedelta(hours=1)})
    with pytest.raises(ValidationError):
        InvestigationState(context=context, evidence=(), api_key="unexpected")


@pytest.mark.parametrize("item,changes", [
    (LOG, {"line_number": 0}),
    (LOG, {"timestamp": NOW.replace(tzinfo=None)}),
    (LOG, {"raw_line": "unexpected"}),
    (GIT, {"commit_sha": "not-a-commit"}),
    (API, {"status_code": 700}),
    (API, {"route": "/payments?query=value"}),
])
def test_invalid_evidence_is_rejected(context, item, changes):
    with pytest.raises(ValidationError):
        InvestigationState(context=context, evidence=({**item.model_dump(), **changes},))


def test_rejects_duplicate_and_unrelated_evidence(context):
    with pytest.raises(ValidationError, match="Duplicate evidence"):
        InvestigationState(context=context, evidence=(LOG, LOG))
    with pytest.raises(ValidationError, match="analyst"):
        AgentInput(context=context, agent=Analyst.GIT, evidence=(API,))
    with pytest.raises(ValidationError, match="evidence_ids"):
        Finding(explanation="Unknown", confidence="low", evidence_ids=())


@pytest.mark.parametrize("status", [AgentStatus.FAILED, AgentStatus.SKIPPED])
def test_unavailable_analyst_cannot_produce_findings(context, status):
    result = AgentResult(
        investigation_id=context.investigation_id, agent=Analyst.GIT, status=status, summary="Unavailable",
    )
    state = InvestigationState(context=context, evidence=(LOG,), results=(result,))
    assert not state.for_agent(Analyst.GIT).evidence
    with pytest.raises(ValidationError, match="completed"):
        AgentResult.model_validate({**result.model_dump(), "findings": result_for(context, "git", GIT.reference).findings})


def test_rejects_foreign_results_and_out_of_scope_references(context):
    result = result_for(context, Analyst.LOG, LOG.reference)
    with pytest.raises(ValueError, match="analyst"):
        result.validate_for(AgentInput(context=context, agent=Analyst.API, evidence=(API,)))
    with pytest.raises(ValidationError, match="investigation"):
        InvestigationState(
            context=context, evidence=(LOG,), results=({**result.model_dump(), "investigation_id": uuid4()},),
        )
    for reference in (API.reference, "log:99"):
        with pytest.raises(ValidationError, match="outside"):
            InvestigationState(
                context=context, evidence=(LOG, API), results=(result_for(context, Analyst.LOG, reference),),
            )


def test_reducer_is_order_independent_and_replay_safe(context):
    log = result_for(context, Analyst.LOG, LOG.reference)
    git = result_for(context, Analyst.GIT, GIT.reference)
    assert merge_results((log,), (git,)) == merge_results((git,), (log,))
    assert merge_results((log,), (log,)) == (log,)
    with pytest.raises(ValueError, match="Conflicting"):
        merge_results((log,), (result_for(context, Analyst.LOG, "log:21"),))


def test_langgraph_merges_independent_node_outputs(context):
    def node(analyst):
        def run(state: InvestigationState):
            data = state.for_agent(analyst)
            item, = data.evidence
            result = result_for(data.context, data.agent, item.reference)
            return {"results": (result,)}

        return run

    initial = InvestigationState(context=context, evidence=(LOG, GIT, API, CODE))
    graph = StateGraph(InvestigationState)
    for analyst in Analyst:
        graph.add_node(analyst.value, node(analyst))
        graph.add_edge(START, analyst.value)
        graph.add_edge(analyst.value, END)
    final = InvestigationState.model_validate(graph.compile().invoke(initial))
    assert not initial.results
    assert {result.agent for result in final.results} == set(Analyst)
    assert InvestigationState.model_validate_json(final.model_dump_json()) == final
