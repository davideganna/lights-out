"""Webhook listener, Trello webhook API calls and `lights-out webhooks`; localhost only."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import threading
import time

import httpx
import pytest

from lights_out import cli
from lights_out.core.config import Config, Lists
from lights_out.integrations.trello import TrelloClient, TrelloError
from lights_out.orchestration import webhooks
from lights_out.orchestration.scheduler import Scheduler
from lights_out.orchestration.webhooks import (
    MAX_BODY,
    build_webhook_server,
    github_action,
    is_relevant_trello_action,
    verify_github,
    verify_trello,
)
from lights_out.reporting.store import Store
from tests.test_scheduler import FakePipeline, FakeTrello

SECRET = "api-secret"
GH_SECRET = "gh-secret"
URL = "https://lo.example.com/webhooks/trello"


def sign(body: bytes, secret=SECRET, url=URL) -> str:
    return base64.b64encode(hmac.new(secret.encode(), body + url.encode(), hashlib.sha1).digest()).decode()


def action(kind, **data) -> dict:
    return {"action": {"type": kind, "data": data}}


READY = action("updateCard", listAfter={"name": "Queued"}, listBefore={"name": "Backlog"})


@pytest.fixture
def cfg(tmp_path) -> Config:
    return Config(
        trello_api_key="k",
        trello_token="tok-SECRET",
        trello_board_id="board",
        github_token="",
        repo_labels={"app": "o/app"},
        data_dir=tmp_path,
        webhook_port=8081,
        public_url="https://lo.example.com",
        trello_api_secret=SECRET,
        github_webhook_secret=GH_SECRET,
        default_repo="o/default",
    )


# --- signature -----------------------------------------------------------------------------------


def test_verify_valid_and_invalid():
    body = b'{"a": 1}'
    good = sign(body)
    assert verify_trello(SECRET, body, URL, good)
    assert not verify_trello(SECRET, body, URL, sign(body, secret="other"))
    assert not verify_trello(SECRET, b"other", URL, good)
    assert not verify_trello(SECRET, body, URL + "x", good)
    assert not verify_trello(SECRET, body, URL, None)
    assert not verify_trello(SECRET, body, URL, "")


def test_verify_uses_constant_time_compare(monkeypatch):
    calls = []
    real = hmac.compare_digest

    def spy(a, b):
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(webhooks.hmac, "compare_digest", spy)
    assert verify_trello(SECRET, b"x", URL, sign(b"x"))
    assert len(calls) == 1


# --- relevance -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload, expected",
    [
        (READY, True),
        (action("createCard", list={"name": "Queued"}), True),
        (action("commentCard", list={"name": "Needs Info"}), True),
        (action("updateCard", listAfter={"name": "Done"}), False),
        (action("updateCard", desc="x"), False),  # moved within the list / no listAfter
        (action("commentCard", list={"name": "Done"}), False),
        (action("createCard", list={"name": "Done"}), False),
        (action("deleteCard", list={"name": "Queued"}), False),
        ({}, False),
        ({"action": None}, False),
        ({"action": {"type": "updateCard", "data": "x"}}, False),
        ({"action": {"type": "updateCard", "data": {"listAfter": None}}}, False),
    ],
)
def test_is_relevant(payload, expected):
    assert is_relevant_trello_action(payload, Lists()) is expected


# --- server --------------------------------------------------------------------------------------


@pytest.fixture
def listener(cfg):
    events = []
    server = build_webhook_server(cfg, lambda: events.append(1), host="127.0.0.1", port=0)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    yield base, events
    server.shutdown()
    server.server_close()


def _wait_for(cond, timeout=2.0):
    deadline = time.monotonic() + timeout
    while not cond() and time.monotonic() < deadline:
        time.sleep(0.01)


def post(base, payload, sig=True, path="/webhooks/trello", raw=None):
    body = raw if raw is not None else json.dumps(payload).encode()
    headers = {"X-Trello-Webhook": sign(body)} if sig is True else ({"X-Trello-Webhook": sig} if sig else {})
    return httpx.post(base + path, content=body, headers=headers)


def test_head_ok(listener):
    base, _ = listener
    assert httpx.head(base + "/webhooks/trello").status_code == 200
    assert httpx.head(base + "/webhooks/trello?x=1").status_code == 200
    assert httpx.head(base + "/").status_code == 404


def test_other_paths_404(listener):
    base, events = listener
    assert httpx.get(base + "/").status_code == 404
    assert httpx.get(base + "/webhooks/other").status_code == 404
    assert httpx.get(base + "/healthz").status_code == 404
    assert httpx.get(base + "/webhooks/trello").status_code == 404
    assert httpx.put(base + "/webhooks/trello").status_code == 404
    assert httpx.delete(base + "/webhooks/trello").status_code == 404
    assert post(base, READY, path="/index.html").status_code == 404
    assert events == []


def test_valid_relevant_post_calls_on_event(listener):
    base, events = listener
    assert post(base, READY).status_code == 200
    _wait_for(lambda: events)  # the 200 is sent before on_event runs
    assert events == [1]


def test_irrelevant_post_is_ok_but_silent(listener):
    base, events = listener
    assert post(base, action("updateCard", listAfter={"name": "Done"})).status_code == 200
    assert events == []


def test_invalid_json_with_valid_signature_is_ok(listener):
    base, events = listener
    assert post(base, None, raw=b"not json").status_code == 200
    assert events == []


@pytest.mark.parametrize("sig", [False, "bogus"])
def test_bad_signature_401(listener, caplog, sig):
    base, events = listener
    with caplog.at_level(logging.WARNING):
        assert post(base, READY, sig=sig).status_code == 401
    assert events == []
    assert any(r.levelno == logging.WARNING for r in caplog.records)
    assert SECRET not in caplog.text and "bogus" not in caplog.text


def test_body_over_cap_413(listener):
    base, events = listener
    r = post(base, None, raw=b"x" * (MAX_BODY + 1))
    assert r.status_code == 413
    assert events == []


def test_missing_content_length_411(listener):
    base, _ = listener
    host, port = base.removeprefix("http://").split(":")
    import socket

    with socket.create_connection((host, int(port)), timeout=5) as s:
        s.sendall(b"POST /webhooks/trello HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        assert s.recv(100).startswith(b"HTTP/1.0 411")


# --- scheduler wake ------------------------------------------------------------------------------


@pytest.fixture
def sched(tmp_path, cfg):
    cfg.poll_seconds = 3600
    cfg.reports_dir.mkdir(parents=True, exist_ok=True)
    store = Store(tmp_path / "s.db")
    trello = FakeTrello([])
    s = Scheduler(cfg, trello, store, FakePipeline(store, trello))
    s.counter = 0
    real = s.work_once

    async def counting():
        s.counter += 1
        return await real()

    s.work_once = counting
    return s


async def _until(cond, timeout=2.0):
    async def poll():
        while not cond():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(poll(), timeout)


def test_wake_before_run_does_nothing(sched):
    sched.wake()  # must not raise


async def test_wake_from_thread_ends_the_wait(sched):
    task = asyncio.create_task(sched.run_forever())
    try:
        await _until(lambda: sched.counter == 1)
        await asyncio.sleep(0.1)
        assert sched.counter == 1  # idle, would wait an hour
        threading.Thread(target=sched.wake).start()
        await _until(lambda: sched.counter == 2)
    finally:
        sched.stop.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_listener_wakes_scheduler_only_for_relevant_actions(sched, cfg):
    server = build_webhook_server(cfg, sched.wake, host="127.0.0.1", port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    task = asyncio.create_task(sched.run_forever())
    try:
        await _until(lambda: sched.counter == 1)
        irrelevant = action("updateCard", listAfter={"name": "Done"})
        assert (await asyncio.to_thread(post, base, irrelevant)).status_code == 200
        await asyncio.sleep(0.3)
        assert sched.counter == 1
        assert (await asyncio.to_thread(post, base, READY)).status_code == 200
        await _until(lambda: sched.counter == 2)
    finally:
        server.shutdown()
        server.server_close()
        sched.stop.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


# --- Trello API ----------------------------------------------------------------------------------


def client_with(handler) -> tuple[TrelloClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def wrapped(req):
        seen.append(req)
        return handler(req)

    http = httpx.Client(base_url="https://api.trello.com/1", transport=httpx.MockTransport(wrapped))
    return TrelloClient("k", "tok-SECRET", "board", http=http), seen


def test_webhook_api_calls():
    c, seen = client_with(lambda r: httpx.Response(200, json=[{"id": "w1"}] if r.method == "GET" else {"id": "w1"}))
    assert c.webhooks() == [{"id": "w1"}]
    c.create_webhook(URL, "board")
    c.update_webhook("w1", URL, "board")
    c.delete_webhook("w1")
    get, post_, put, delete = seen
    assert (get.method, get.url.path) == ("GET", "/1/tokens/tok-SECRET/webhooks")
    assert (post_.method, post_.url.path) == ("POST", "/1/webhooks")
    assert dict(post_.url.params) == {"callbackURL": URL, "idModel": "board", "description": "lights-out"}
    assert (put.method, put.url.path) == ("PUT", "/1/webhooks/w1")
    assert dict(put.url.params) == {"callbackURL": URL, "idModel": "board", "active": "true"}
    assert (delete.method, delete.url.path) == ("DELETE", "/1/webhooks/w1")


def test_webhooks_error_hides_token():
    c, _ = client_with(lambda r: httpx.Response(401, text="invalid token tok-SECRET"))
    with pytest.raises(TrelloError) as e:
        c.webhooks()
    assert "tok-SECRET" not in str(e.value) and "***" in str(e.value)


# --- CLI -----------------------------------------------------------------------------------------


def hooks_handler(existing):
    def handler(req):
        if req.method == "GET":
            return httpx.Response(200, json=existing)
        return httpx.Response(200, json={"id": "new"})

    return handler


def test_register_creates_when_missing(cfg, capsys):
    c, seen = client_with(hooks_handler([{"id": "o", "callbackURL": "https://other/x"}]))
    assert cli.cmd_webhooks(cfg, "register", c) == 0
    assert [(r.method, r.url.path) for r in seen[1:]] == [("POST", "/1/webhooks")]
    assert seen[1].url.params["idModel"] == "board"
    assert "Created" in capsys.readouterr().out


def test_register_updates_existing(cfg, capsys):
    c, seen = client_with(hooks_handler([{"id": "w9", "callbackURL": URL, "active": False}]))
    assert cli.cmd_webhooks(cfg, "register", c) == 0
    assert [(r.method, r.url.path) for r in seen[1:]] == [("PUT", "/1/webhooks/w9")]
    assert "Updated" in capsys.readouterr().out


def test_list_output(cfg, capsys):
    c, _ = client_with(hooks_handler([{"id": "w1", "idModel": "board", "callbackURL": URL, "active": True}]))
    assert cli.cmd_webhooks(cfg, "list", c) == 0
    assert f"w1  board  {URL}  active=True" in capsys.readouterr().out
    c, _ = client_with(hooks_handler([]))
    assert cli.cmd_webhooks(cfg, "list", c) == 0
    assert "No webhooks" in capsys.readouterr().out


def test_list_works_without_public_url(cfg):
    cfg.public_url = ""
    c, _ = client_with(hooks_handler([]))
    assert cli.cmd_webhooks(cfg, "list", c) == 0
    assert cli.cmd_webhooks(cfg, "register", c) == 2
    assert cli.cmd_webhooks(cfg, "delete", c) == 2


def test_delete_only_matching(cfg, capsys):
    c, seen = client_with(
        hooks_handler([{"id": "a", "callbackURL": "https://other/x"}, {"id": "b", "callbackURL": URL}])
    )
    assert cli.cmd_webhooks(cfg, "delete", c) == 0
    assert [(r.method, r.url.path) for r in seen[1:]] == [("DELETE", "/1/webhooks/b")]


def test_delete_none_matching(cfg, capsys):
    c, seen = client_with(hooks_handler([{"id": "a", "callbackURL": "https://other/x"}]))
    assert cli.cmd_webhooks(cfg, "delete", c) == 0
    assert len(seen) == 1
    assert f"No webhook for {URL}" in capsys.readouterr().out


def test_jira_is_rejected(cfg):
    cfg.tracker = "jira"
    assert cli.cmd_webhooks(cfg, "list", object()) == 2


def test_api_error_exits_1(cfg, capsys):
    c, _ = client_with(lambda r: httpx.Response(500, text="boom"))
    assert cli.cmd_webhooks(cfg, "list", c) == 1
    assert "FAILED" in capsys.readouterr().err


# --- GitHub --------------------------------------------------------------------------------------


def gh_sign(body: bytes, secret=GH_SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def test_verify_github():
    body = b'{"a": 1}'
    good = gh_sign(body)
    assert verify_github(GH_SECRET, body, good)
    assert not verify_github(GH_SECRET, body, gh_sign(body, "other"))
    assert not verify_github(GH_SECRET, b"tampered", good)
    assert not verify_github(GH_SECRET, body, None)
    assert not verify_github(GH_SECRET, body, "")
    assert not verify_github(GH_SECRET, body, good.removeprefix("sha256="))


def test_verify_github_uses_constant_time_compare(monkeypatch):
    calls = []
    real = hmac.compare_digest
    monkeypatch.setattr(webhooks.hmac, "compare_digest", lambda a, b: calls.append(1) or real(a, b))
    assert verify_github(GH_SECRET, b"x", gh_sign(b"x"))
    assert len(calls) == 1


def gh_payload(action_, repo="o/app", **extra) -> dict:
    return {"action": action_, "repository": {"full_name": repo}, **extra}


ALLOWED = {"o/app", "o/default"}
PR_COMMENT = gh_payload("created", issue={"pull_request": {"url": "u"}})
CI_DONE = gh_payload("completed", check_suite={"head_sha": "abc"})


@pytest.mark.parametrize(
    "event, payload, expected",
    [
        ("issue_comment", PR_COMMENT, "pr"),
        ("pull_request_review", gh_payload("submitted"), "pr"),
        ("pull_request_review_comment", gh_payload("created"), "pr"),
        ("pull_request", gh_payload("closed"), "pr"),
        ("check_suite", CI_DONE, "ci"),
        ("issue_comment", gh_payload("created", issue={}), None),
        ("issue_comment", gh_payload("edited", issue={"pull_request": {}}), None),
        ("pull_request", gh_payload("opened"), None),
        ("pull_request_review", gh_payload("dismissed"), None),
        ("check_suite", gh_payload("requested"), None),
        ("push", gh_payload("created"), None),
        ("pull_request", {}, None),
        ("pull_request", {"action": "closed", "repository": None}, None),
        ("issue_comment", {"action": "created", "repository": {"full_name": "o/app"}}, None),
        ("pull_request", gh_payload("closed", repo="x/other"), None),
        ("pull_request", gh_payload("closed", repo="O/APP"), "pr"),
        ("pull_request", gh_payload("closed", repo="o/default"), "pr"),
    ],
)
def test_github_action(event, payload, expected):
    assert github_action(event, payload, ALLOWED) == expected


@pytest.fixture
def gh_listener(cfg):
    prs, cis = [], []
    server = build_webhook_server(
        cfg, lambda: None, host="127.0.0.1", port=0, on_pr_event=lambda: prs.append(1), on_ci_done=cis.append
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", prs, cis
    server.shutdown()
    server.server_close()


def gh_post(base, payload, event="pull_request", sig=True):
    body = json.dumps(payload).encode()
    headers = {"X-GitHub-Event": event}
    if sig is True:
        headers["X-Hub-Signature-256"] = gh_sign(body)
    elif sig:
        headers["X-Hub-Signature-256"] = sig
    return httpx.post(base + "/webhooks/github", content=body, headers=headers)


def test_github_valid_pr_and_ci_events(gh_listener):
    base, prs, cis = gh_listener
    assert gh_post(base, gh_payload("closed")).status_code == 200
    assert gh_post(base, CI_DONE, event="check_suite").status_code == 200
    _wait_for(lambda: prs and cis)
    assert prs == [1] and cis == ["abc"]
    assert httpx.head(base + "/webhooks/github").status_code == 200


def test_github_irrelevant_event_is_ok_but_silent(gh_listener):
    base, prs, cis = gh_listener
    assert gh_post(base, gh_payload("opened")).status_code == 200
    assert gh_post(base, gh_payload("closed", repo="x/unknown")).status_code == 200
    assert gh_post(base, gh_payload("closed"), event="ping").status_code == 200
    assert prs == [] and cis == []


@pytest.mark.parametrize("sig", [False, "sha256=bogus"])
def test_github_bad_signature_401(gh_listener, caplog, sig):
    base, prs, cis = gh_listener
    with caplog.at_level(logging.WARNING):
        assert gh_post(base, gh_payload("closed"), sig=sig).status_code == 401
    assert prs == [] and cis == []
    assert any(r.levelno == logging.WARNING for r in caplog.records)
    assert GH_SECRET not in caplog.text and "bogus" not in caplog.text


def test_github_endpoint_off_without_secret(cfg):
    cfg.github_webhook_secret = ""
    prs = []
    server = build_webhook_server(cfg, lambda: None, host="127.0.0.1", port=0, on_pr_event=lambda: prs.append(1))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        assert gh_post(base, gh_payload("closed")).status_code == 404
        assert httpx.head(base + "/webhooks/github").status_code == 404
        assert prs == []
    finally:
        server.shutdown()
        server.server_close()


class _Watcher:
    def __init__(self):
        self.calls = 0
        self.due = threading.Event()

    def mark_due(self):
        self.due.set()

    async def maybe_check(self):
        if self.due.is_set():
            self.due.clear()
            self.calls += 1

    async def check_now(self):
        pass


async def test_github_event_wakes_pr_watcher_end_to_end(cfg, tmp_path):
    cfg.poll_seconds = 3600
    cfg.pr_poll_seconds = 3600
    trello = FakeTrello([])
    store = Store(tmp_path / "s.db")
    sched = Scheduler(cfg, trello, store, FakePipeline(store, trello), pr_watcher=(w := _Watcher()))
    server = build_webhook_server(
        cfg, sched.wake, host="127.0.0.1", port=0, on_pr_event=sched.wake_pr_watcher, on_ci_done=lambda s: None
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    task = asyncio.create_task(sched.run_forever())
    try:
        await asyncio.sleep(0.2)
        assert w.calls == 0
        await asyncio.to_thread(gh_post, base, gh_payload("opened"))
        await asyncio.sleep(0.2)
        assert w.calls == 0
        await asyncio.to_thread(gh_post, base, gh_payload("submitted"), "pull_request_review")
        for _ in range(100):
            if w.calls:
                break
            await asyncio.sleep(0.02)
        assert w.calls == 1
    finally:
        sched.stop.set()
        sched.wake()
        await asyncio.wait_for(task, 5)
        server.shutdown()
        server.server_close()
