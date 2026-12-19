"""API -> Redis broker -> real worker process -> real LLM, driven only over HTTP (SSE + approve).
Run: uv run pytest tests/evals/test_api_live.py -m evals"""

import json

import httpx
import pytest

from app.api.main import app
from app.config import get_settings

pytestmark = pytest.mark.evals
S = get_settings()
PATIENT = {"X-API-Key": S.PATIENT_API_KEY.get_secret_value()}
CLINICIAN = {"X-API-Key": S.CLINICIAN_API_KEY.get_secret_value()}


def sse(body: str) -> list[dict]:
    return [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]


async def test_emergency_over_http(worker):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=180) as c:
        r = await c.post(
            "/tasks",
            headers=PATIENT,
            json={"message": "crushing chest pain down my left arm, sweating"},
        )
        assert r.status_code == 202
        t = r.json()["thread_id"]

        patient = sse(
            (await c.get(f"/tasks/{t}/stream", headers=PATIENT)).text
        )  # follows the live run
        assert patient[-1]["type"] == "waiting_for_clinician"
        assert any(
            "emergency" in e["data"].get("content", "").lower()
            for e in patient
            if e["type"] == "assistant_message"
        )

        approval_id = (await c.get(f"/tasks/{t}", headers=CLINICIAN)).json()["pending_approval"][
            "approval_id"
        ]
        queue = (
            await c.get(
                "/approvals/pending?action=emergency_escalation&limit=500", headers=CLINICIAN
            )
        ).json()
        card = next(x for x in queue if x["approval_id"] == approval_id)
        assert card["priority"] == "critical"

        last = patient[-1]["seq"]
        r = await c.post(
            f"/tasks/{t}/approve",
            headers=CLINICIAN,
            json={
                "approval_id": card["approval_id"],
                "decision": "approved",
                "reviewer_id": "dr_1",
            },
        )
        assert r.status_code == 202

        rest = sse(
            (
                await c.get(f"/tasks/{t}/stream", headers={**CLINICIAN, "Last-Event-ID": str(last)})
            ).text
        )
        assert rest[0]["seq"] == last + 1 and rest[0]["type"] == "approval_resolved"
        assert rest[-1]["type"] == "done" and rest[-1]["data"] == {"status": "escalated"}
        assert (await c.get(f"/tasks/{t}", headers=PATIENT)).json()["status"] == "escalated"
