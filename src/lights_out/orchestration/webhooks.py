"""Optional webhook listener (hosted mode): wakes the scheduler when the Trello board changes.

It runs on its own port and serves only /webhooks/... paths, so the dashboard is never exposed
with it. Polling remains the fallback; the listener only shortens the wait.
"""

from __future__ import annotations

import base64
import functools
import hashlib
import hmac
import json
import logging
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Literal

from ..core.config import Config, Lists

log = logging.getLogger(__name__)

MAX_BODY = 1_000_000
TRELLO_PATH = "/webhooks/trello"
GITHUB_PATH = "/webhooks/github"


def trello_signature(secret: str, body: bytes, callback_url: str) -> str:
    digest = hmac.new(secret.encode(), body + callback_url.encode(), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


def verify_trello(secret: str, body: bytes, callback_url: str, header: str | None) -> bool:
    if not header:
        return False
    expected = trello_signature(secret, body, callback_url)
    return hmac.compare_digest(expected.encode(), header.encode())


def is_relevant_trello_action(payload: dict, lists: Lists) -> bool:
    """A card moved into / created in the ready list, or a comment on a card in Needs Info."""
    try:
        action = payload["action"]
        kind = action["type"]
        data = action["data"]
        if kind == "updateCard":
            return data["listAfter"]["name"] == lists.ready
        if kind == "createCard":
            return data["list"]["name"] == lists.ready
        if kind == "commentCard":
            return data["list"]["name"] == lists.needs_info
    except (KeyError, TypeError):
        return False
    return False


def verify_github(secret: str, body: bytes, header: str | None) -> bool:
    if not header:
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), header.encode())


def github_action(event: str | None, payload: dict, allowed_repos: set[str]) -> Literal["pr", "ci"] | None:
    """Which wake-up (if any) a GitHub event calls for. Pure; malformed payloads give None."""
    try:
        repo = payload["repository"]["full_name"]
        if not isinstance(repo, str) or repo.lower() not in {r.lower() for r in allowed_repos}:
            return None
        action = payload["action"]
        if event == "issue_comment":
            return "pr" if action == "created" and payload["issue"].get("pull_request") else None
        if event == "pull_request_review":
            return "pr" if action == "submitted" else None
        if event == "pull_request_review_comment":
            return "pr" if action == "created" else None
        if event == "pull_request":
            return "pr" if action == "closed" else None
        if event == "check_suite":
            return "ci" if action == "completed" else None
    except (KeyError, TypeError, AttributeError):
        return None
    return None


class _WebhookHandler(BaseHTTPRequestHandler):
    def __init__(
        self,
        cfg: Config,
        on_event: Callable[[], None],
        on_pr_event: Callable[[], None] | None,
        on_ci_done: Callable[[str], object] | None,
        *args,
        **kwargs,
    ):
        self.cfg = cfg
        self.on_event = on_event
        self.on_pr_event = on_pr_event
        self.on_ci_done = on_ci_done
        super().__init__(*args, **kwargs)

    def log_message(self, *args):
        pass

    def _path(self) -> str:
        return self.path.split("?", 1)[0]

    def _reply(self, status: int) -> None:
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _not_found(self) -> None:
        self._reply(404)

    do_GET = do_PUT = do_DELETE = do_PATCH = _not_found

    def do_HEAD(self) -> None:
        path = self._path()
        ok = path == TRELLO_PATH or (path == GITHUB_PATH and bool(self.cfg.github_webhook_secret))
        self._reply(200 if ok else 404)

    def _read_body(self) -> bytes | None:
        """The request body, or None after replying 411/413."""
        try:
            length = int(self.headers.get("Content-Length", ""))
            if length < 0:
                raise ValueError
        except ValueError:
            self._reply(411)
            return None
        if length > MAX_BODY:
            self.close_connection = True
            self._reply(413)
            return None
        return self.rfile.read(length)

    def do_POST(self) -> None:
        path = self._path()
        if path == GITHUB_PATH and self.cfg.github_webhook_secret:
            return self._github()
        if path != TRELLO_PATH:
            return self._reply(404)
        body = self._read_body()
        if body is None:
            return
        if not verify_trello(
            self.cfg.trello_api_secret, body, self.cfg.webhook_callback_url, self.headers.get("X-Trello-Webhook")
        ):
            log.warning("Rejected a Trello webhook call with a missing or invalid signature")
            return self._reply(401)
        self._reply(200)
        try:
            payload = json.loads(body)
        except ValueError:
            log.debug("Trello webhook body is not valid JSON")
            return
        if isinstance(payload, dict) and is_relevant_trello_action(payload, self.cfg.lists):
            self.on_event()

    def _github(self) -> None:
        body = self._read_body()
        if body is None:
            return
        if not verify_github(self.cfg.github_webhook_secret, body, self.headers.get("X-Hub-Signature-256")):
            log.warning("Rejected a GitHub webhook call with a missing or invalid signature")
            return self._reply(401)
        self._reply(200)
        event = self.headers.get("X-GitHub-Event")
        if event == "ping":
            return
        try:
            payload = json.loads(body)
        except ValueError:
            log.debug("GitHub webhook body is not valid JSON")
            return
        if not isinstance(payload, dict):
            return
        allowed = set(self.cfg.repo_labels.values())
        if self.cfg.default_repo:
            allowed.add(self.cfg.default_repo)
        action = github_action(event, payload, allowed)
        if action == "pr" and self.on_pr_event is not None:
            self.on_pr_event()
        elif action == "ci" and self.on_ci_done is not None:
            self.on_ci_done(payload["check_suite"]["head_sha"])


def build_webhook_server(
    cfg: Config,
    on_event: Callable[[], None],
    host: str = "0.0.0.0",
    port: int | None = None,
    *,
    on_pr_event: Callable[[], None] | None = None,
    on_ci_done: Callable[[str], object] | None = None,
) -> ThreadingHTTPServer:
    handler = functools.partial(_WebhookHandler, cfg, on_event, on_pr_event, on_ci_done)
    return ThreadingHTTPServer((host, cfg.webhook_port if port is None else port), handler)


def serve_webhooks(
    cfg: Config,
    on_event: Callable[[], None],
    *,
    on_pr_event: Callable[[], None] | None = None,
    on_ci_done: Callable[[str], object] | None = None,
) -> threading.Thread:
    server = build_webhook_server(cfg, on_event, on_pr_event=on_pr_event, on_ci_done=on_ci_done)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    log.info(
        "Webhooks on port %d, callback %s, GitHub endpoint %s",
        cfg.webhook_port,
        cfg.webhook_callback_url,
        "on" if cfg.github_webhook_secret else "off",
    )
    return thread
