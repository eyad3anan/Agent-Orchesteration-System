"""Thin client for the CareFlow API. The frontend talks to the API only (never the DB or LLMs)."""

import json
from collections.abc import Iterator

import httpx

from app.config import get_frontend_settings


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


class CareFlowClient:
    def __init__(self, http: httpx.Client, api_key: str):
        self.http, self.headers = http, {"X-API-Key": api_key}

    @classmethod
    def for_role(cls, role: str) -> "CareFlowClient":
        s = get_frontend_settings()
        key = s.CLINICIAN_API_KEY if role == "clinician" else s.PATIENT_API_KEY
        # read timeout covers one SSE stream: a run (several LLM calls) or a 15 s ping gap
        http = httpx.Client(base_url=s.API_URL, timeout=httpx.Timeout(10, read=120))
        return cls(http, key.get_secret_value())

    def _call(self, method: str, path: str, **kw) -> dict | list:
        try:
            r = self.http.request(method, path, headers=self.headers, **kw)
        except httpx.TransportError as e:
            raise ApiError(0, "unreachable", "The CareFlow API is not reachable.") from e
        if r.is_error:
            err = (
                r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
            ).get("error", {})
            raise ApiError(
                r.status_code, err.get("code", "http_error"), err.get("message", r.reason_phrase)
            )
        return r.json()

    def send_message(
        self, text: str, thread_id: str | None = None, patient_id: str | None = None
    ) -> dict:
        return self._call(
            "POST",
            "/tasks",
            json={"thread_id": thread_id, "patient_id": patient_id, "message": text},
        )

    def task(self, thread_id: str) -> dict:
        return self._call("GET", f"/tasks/{thread_id}")

    def events(self, thread_id: str, after: int = 0) -> Iterator[dict]:
        """Events after `after` for the current run; ends when the run pauses or finishes."""
        headers = self.headers | {"Last-Event-ID": str(after)}
        try:
            with self.http.stream("GET", f"/tasks/{thread_id}/stream", headers=headers) as r:
                if r.is_error:
                    r.read()
                    err = r.json().get("error", {})
                    raise ApiError(
                        r.status_code, err.get("code", "http_error"), err.get("message", "")
                    )
                for line in r.iter_lines():
                    if line.startswith("data: "):  # our events are one JSON line each
                        yield json.loads(line[6:])
        except httpx.TransportError as e:
            raise ApiError(0, "unreachable", "The CareFlow API is not reachable.") from e

    def approve(
        self,
        thread_id: str,
        approval_id: str,
        decision: str,
        reviewer_id: str,
        edited_payload: dict | None = None,
        note: str | None = None,
    ) -> dict:
        body = {
            "approval_id": approval_id,
            "decision": decision,
            "reviewer_id": reviewer_id,
            "edited_payload": edited_payload,
            "note": note,
        }
        return self._call("POST", f"/tasks/{thread_id}/approve", json=body)

    def pending(self, action: str | None = None, limit: int = 50) -> list[dict]:
        params = {"limit": limit} | ({"action": action} if action else {})
        return self._call("GET", "/approvals/pending", params=params)

    def history(self, thread_id: str) -> list[dict]:
        return self._call("GET", f"/tasks/{thread_id}/history")
