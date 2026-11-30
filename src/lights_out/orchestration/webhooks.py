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

from ..core.config import Config, Lists

log = logging.getLogger(__name__)

MAX_BODY = 1_000_000
TRELLO_PATH = "/webhooks/trello"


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


class _WebhookHandler(BaseHTTPRequestHandler):
    def __init__(self, cfg: Config, on_event: Callable[[], None], *args, **kwargs):
        self.cfg = cfg
        self.on_event = on_event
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
        self._reply(200 if self._path() == TRELLO_PATH else 404)

    def do_POST(self) -> None:
        if self._path() != TRELLO_PATH:
            return self._reply(404)
        try:
            length = int(self.headers.get("Content-Length", ""))
            if length < 0:
                raise ValueError
        except ValueError:
            return self._reply(411)
        if length > MAX_BODY:
            self.close_connection = True
            return self._reply(413)
        body = self.rfile.read(length)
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


def build_webhook_server(
    cfg: Config, on_event: Callable[[], None], host: str = "0.0.0.0", port: int | None = None
) -> ThreadingHTTPServer:
    handler = functools.partial(_WebhookHandler, cfg, on_event)
    return ThreadingHTTPServer((host, cfg.webhook_port if port is None else port), handler)


def serve_webhooks(cfg: Config, on_event: Callable[[], None]) -> threading.Thread:
    server = build_webhook_server(cfg, on_event)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    log.info("Webhooks on port %d, callback %s", cfg.webhook_port, cfg.webhook_callback_url)
    return thread
