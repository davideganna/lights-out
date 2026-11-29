"""A recorded-style fake of the Jira Cloud REST API for tests (httpx.MockTransport, no network)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from lights_out.integrations.jira import JiraClient

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "jira"
BASE = "https://acme.atlassian.net"


def fixture(name: str):
    return json.loads((FIXTURES / f"{name}.json").read_text())


class FakeJira:
    """Serves the fixtures and records every request as (method, path, json body)."""

    def __init__(self, routes: dict | None = None):
        self.routes = routes or {}  # (method, path) -> JSON, or a callable(request) -> JSON
        self.requests: list[tuple[str, str, object]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/rest/api/3")
        body = json.loads(request.content) if request.content else None
        self.requests.append((request.method, path, body))
        found = self.routes.get((request.method, path))
        if found is None:
            return httpx.Response(404, text=f"no route {request.method} {path}")
        if isinstance(found, httpx.Response):
            return found
        return httpx.Response(200, json=found(request) if callable(found) else found)

    def client(self, jql: str = "", token: str = "s3cret-token") -> JiraClient:
        http = httpx.Client(
            transport=httpx.MockTransport(self),
            base_url=f"{BASE}/rest/api/3",
            auth=("bot@example.com", token),
        )
        return JiraClient(BASE, "bot@example.com", token, "LO", jql, http=http)

    def calls(self, method: str) -> list[tuple[str, object]]:
        return [(p, b) for m, p, b in self.requests if m == method]


class FakeJiraProject(FakeJira):
    """One issue (LO-12) whose status changes when a transition is posted; any status is reachable."""

    STATUSES = [
        "Queued",
        "Triaged",
        "In Progress",
        "Verifying",
        "Reviewing",
        "PR Opened",
        "Needs Info",
        "Failed",
        "Done",
    ]

    def __init__(self):
        super().__init__()
        self.status = "Queued"
        self.history: list[str] = []  # "comment" / "-> Status", in order
        issue = fixture("issue")
        self.routes = {
            ("POST", "/search/jql"): {
                "issues": [{"key": "LO-12", "fields": {"summary": "Add filter", "labels": ["app"]}}]
            },
            ("GET", "/issue/LO-12"): lambda r: {
                **issue,
                "fields": {**issue["fields"], "status": {"name": self.status}},
            },
            ("GET", "/myself"): {"accountId": "acc-bot"},
            ("GET", "/issue/LO-12/changelog"): {
                "isLast": True,
                "values": [
                    {
                        "created": "2026-11-01T10:00:00.000+0000",
                        "author": {"accountId": "acc-alice", "emailAddress": "alice@example.com"},
                        "items": [{"field": "status", "toString": "Queued"}],
                    }
                ],
            },
            ("GET", "/issue/LO-12/transitions"): lambda r: {
                "transitions": [
                    {"id": str(i), "name": s, "to": {"name": s}}
                    for i, s in enumerate(self.STATUSES)
                    if s != self.status
                ]
            },
            ("POST", "/issue/LO-12/transitions"): self._transition,
            ("POST", "/issue/LO-12/comment"): self._comment,
        }

    def _transition(self, request):
        tid = int(json.loads(request.content)["transition"]["id"])
        self.status = self.STATUSES[tid]
        self.history.append(f"-> {self.status}")
        return {}

    def _comment(self, request):
        self.history.append("comment")
        return {}
