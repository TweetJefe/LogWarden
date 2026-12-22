import json
from uuid import UUID

import pytest

from logwarden.desktop.bridge import DesktopBridge
from logwarden.desktop.profiles import Profiles
from logwarden.reports.models import Report
from logwarden.services.schemas import ServiceCreate
from tests.e2e.helpers import wait_for_run
from tests.e2e.model_server import REPORT_MODEL


@pytest.mark.anyio
async def test_workspace_investigation_from_incident_to_snapshot_and_export(stack, tmp_path):
    client = DesktopBridge(Profiles(tmp_path))

    async def request(action, **kwargs):
        return await client.dispatch({"action": action, **kwargs})

    server = await request("save", server={"kind": "direct", "name": "Lab", "address": stack.url})
    await request("login", server=server, credentials=stack.credentials)
    try:
        service = client.api.create_service(ServiceCreate(
            name="checkout", environment="production", log_path="checkout.jsonl",
        ))
        assert {"id": str(service.id), "name": "checkout", "environment": "production"} in await request("serviceOptions")
        incident = await request("createIncident", data={
            "service_id": str(service.id), "description": "Timeout", "error_code": 500,
        })
        key = incident["id"]
        event = {"timestamp": incident["created_at"], "level": "ERROR", "service_name": "checkout",
                 "message": "database timeout"}
        (stack.workspace / service.log_path).write_text(json.dumps(event) + "\n", encoding="utf-8")
        assert (await request("incident", id=key))["status"] == "open"
        await request("changeStatus", id=key, status="acknowledged")
        page = await request("incidents", status="acknowledged", limit=1)
        assert page["items"][0]["id"] == key
        run = await request("createRun", data={
            "incident_id": key, "model_provider": "openrouter", "model_name": REPORT_MODEL,
        })
        assert not run["queued_at"]
        run_id = run["id"]
        queued = await request("startRun", id=run_id)
        assert queued["queued_at"]
        wait_for_run(client.api, UUID(run_id))
        result = await request("run", id=run_id)
        assert result["status"] == "completed", result["error_message"]
        assert result["result"]["final_report"]["assessment"] == "hypotheses"
        assert (await request("runs", incidentId=key))["items"][0]["id"] == run_id
        assert (await request("snapshot", id=run_id))["lines"][0]["line_number"] == 1
        report = Report.model_validate_json(await request("exportReport", id=run_id, format="json"))
        assert str(report.context.incident_id) == key
        assert "Database timeout observed" in await request("exportReport", id=run_id, format="markdown")
        await request("changeStatus", id=key, status="resolved")
        assert await request("incidents", status="open") == {"items": [], "more": False}
    finally:
        await client.close()
