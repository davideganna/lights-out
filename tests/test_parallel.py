"""Parallel cards (MAX_PARALLEL_CARDS): slots, budget reservation, cancellation and thread safety."""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import threading
import time
from pathlib import Path

import pytest

from lights_out.cli import missing_agent_users
from lights_out.core.config import MAX_PARALLEL_CARDS, Config, ConfigError
from lights_out.core.models import Ticket
from lights_out.orchestration.health import Heartbeat
from lights_out.orchestration.pipeline import Outcome
from lights_out.orchestration.scheduler import Scheduler, run_until_signal
from lights_out.reporting.store import Store

ROOT = Path(__file__).resolve().parent.parent


def card(n: int) -> Ticket:
    return Ticket(id=f"c{n}", short_id=str(n), title=f"card {n}", description="", url=f"u{n}")


class FakeTrello:
    def __init__(self, cards):
        self.lock = threading.Lock()
        self.queued = list(cards)
        self.comments: list[tuple[str, str]] = []

    def cards_in(self, list_name):
        with self.lock:
            return list(self.queued)

    def comment(self, card_id, text):
        self.comments.append((card_id, text))

    def move(self, card_id, list_name, top=True):
        pass

    def done(self, card_id):
        with self.lock:
            self.queued = [c for c in self.queued if c.id != card_id]


class Slot:
    """A pipeline for one slot. `body` runs inside the card's own event loop."""

    def __init__(self, name, store, trello, log, body):
        self.name, self.store, self.trello, self.log, self.body = name, store, trello, log, body

    async def process(self, c, day, budget_usd):
        rid = self.store.start(day=day, card_id=c.id, card_short_id=c.short_id, title=c.title, card_url=c.url)
        self.log.append(("start", self.name, c.short_id, budget_usd, threading.get_ident()))
        try:
            await self.body(c)
        except asyncio.CancelledError:
            self.log.append(("cancelled", self.name, c.short_id))
            self.store.finish(rid, status="interrupted", cost_usd=0)
            raise
        self.store.finish(rid, status="merged", cost_usd=1.0)
        self.trello.done(c.id)
        return Outcome("merged")


class Alerter:
    def __init__(self):
        self.sent = []

    def send(self, event, text):
        self.sent.append((event, text))


@pytest.fixture
def make(tmp_path):
    def make(cards, body, slots=2, **cfg_kw):
        cfg = Config(
            trello_api_key="k",
            trello_token="t",
            trello_board_id="b",
            github_token="",
            repo_labels={"app": "o/app"},
            data_dir=tmp_path,
            poll_seconds=30,  # a finished card must wake the loop, not the poll
            max_parallel_cards=slots,
            **cfg_kw,
        )
        cfg.reports_dir.mkdir(parents=True, exist_ok=True)
        store, trello, log, alerter = Store(tmp_path / "s.db"), FakeTrello(cards), [], Alerter()
        pipes = [Slot(i, store, trello, log, body) for i in range(slots)]
        sched = Scheduler(cfg, trello, store, pipes[0], alerter=alerter, pipelines=pipes)
        return sched, trello, store, log, alerter

    return make


async def test_cards_run_at_the_same_time_in_their_own_threads(make):
    async def body(c):
        time.sleep(0.4)  # a blocking stage (checks, CI wait) must not hold up the other card

    sched, trello, store, log, _ = make([card(1), card(2)], body)
    started = time.monotonic()
    task = asyncio.ensure_future(sched.run_forever())
    while trello.cards_in("Queued"):
        await asyncio.sleep(0.02)
    sched.stop.set()
    sched.wake()
    await asyncio.wait_for(task, 10)
    assert time.monotonic() - started < 0.75
    starts = [e for e in log if e[0] == "start"]
    assert {e[1] for e in starts} == {0, 1}
    assert {e[2] for e in starts} == {"1", "2"}
    assert len({e[4] for e in starts}) == 2
    assert [r.status for r in store.all_runs()] == ["merged", "merged"]


async def test_a_card_in_progress_is_not_picked_up_again(make):
    release = threading.Event()

    async def body(c):
        await asyncio.to_thread(release.wait, 5)

    sched, trello, store, log, _ = make([card(1)], body)
    task = asyncio.ensure_future(sched.run_forever())
    await asyncio.sleep(0.2)
    sched.wake()  # another pass over the queue while card 1 is still in Queued
    await asyncio.sleep(0.2)
    release.set()
    sched.stop.set()
    sched.wake()
    await asyncio.wait_for(task, 10)
    assert [e[2] for e in log if e[0] == "start"] == ["1"]


async def test_running_cards_reserve_their_budget(make):
    release = threading.Event()

    async def body(c):
        await asyncio.to_thread(release.wait, 5)

    sched, trello, store, log, alerter = make(
        [card(1), card(2), card(3), card(4)], body, slots=4, max_day_usd=10, max_ticket_usd=4
    )
    task = asyncio.ensure_future(sched.run_forever())
    for _ in range(100):
        if len([e for e in log if e[0] == "start"]) == 3:
            break
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.1)
    budgets = [e[3] for e in log if e[0] == "start"]
    assert budgets == [4, 4, 2]  # card 4 waits: nothing left after the reservations
    assert "budget" not in [e for e, _ in alerter.sent]  # not spent yet, only reserved
    release.set()
    sched.stop.set()
    sched.wake()
    await asyncio.wait_for(task, 10)


async def test_sigterm_cancels_every_running_card(make):
    async def body(c):
        await asyncio.sleep(30)  # an agent stage

    sched, trello, store, log, _ = make([card(1), card(2)], body)
    task = asyncio.ensure_future(run_until_signal(sched.run_forever(), stop=sched.stop))
    for _ in range(100):
        if len([e for e in log if e[0] == "start"]) == 2:
            break
        await asyncio.sleep(0.02)
    os.kill(os.getpid(), signal.SIGTERM)
    assert await asyncio.wait_for(task, 10) is True
    assert sorted(e[2] for e in log if e[0] == "cancelled") == ["1", "2"]
    assert {r.status for r in store.all_runs()} == {"interrupted"}


async def test_a_crashing_card_is_reported_and_the_loop_goes_on(make):
    async def body(c):
        if c.short_id == "1":
            raise RuntimeError("boom")

    sched, trello, store, log, alerter = make([card(1), card(2)], body)
    trello_done = trello.done

    def done(card_id):
        trello_done(card_id)
        sched.stop.set()
        sched.wake()

    trello.done = done
    await asyncio.wait_for(sched.run_forever(), 10)
    assert any(e == "error" and "card #1" in t and "boom" in t for e, t in alerter.sent)
    assert "2" in [e[2] for e in log if e[0] == "start"]


def test_heartbeat_tracks_every_card():
    hb = Heartbeat()
    hb.set_work("1", "triage")
    hb.set_work("2", "checks")
    _, body = hb.snapshot(900)
    assert (body["current_card"], body["stage"]) == ("1", "triage")
    assert body["cards"] == [{"card": "1", "stage": "triage"}, {"card": "2", "stage": "checks"}]
    hb.clear_work("1")
    _, body = hb.snapshot(900)
    assert (body["current_card"], body["cards"]) == ("2", [{"card": "2", "stage": "checks"}])
    hb.clear_work()
    assert hb.snapshot(900)[1]["cards"] == []


def test_store_is_safe_across_threads(tmp_path):
    store = Store(tmp_path / "s.db")
    errors = []

    def work(n):
        try:
            for i in range(40):
                rid = store.start(day="d", card_id=f"{n}-{i}", card_short_id="1", title="t", card_url="u")
                store.stage(rid, "checks", 0.1)
                store.finish(rid, status="merged", cost_usd=0.2)
                store.day_cost("d")
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(store.all_runs()) == 240


def test_agent_users():
    base = {"trello_api_key": "k", "trello_token": "t", "trello_board_id": "b", "github_token": ""}
    assert Config(**base, agent_user="agent", max_parallel_cards=3).agent_users() == ["agent", "agent2", "agent3"]
    assert Config(**base, agent_user="agent").agent_users() == ["agent"]
    assert Config(**base, max_parallel_cards=2).agent_users() == ["", ""]
    assert missing_agent_users(Config(**base, agent_user="lights-out-no-such-user", max_parallel_cards=2)) == [
        "lights-out-no-such-user",
        "lights-out-no-such-user2",
    ]


@pytest.mark.parametrize(("value", "ok"), [("1", True), ("8", True), ("0", False), ("9", False)])
def test_max_parallel_cards_range(monkeypatch, tmp_path, value, ok):
    for k in ("TRELLO_API_KEY", "TRELLO_TOKEN", "TRELLO_BOARD_ID", "GITHUB_TOKEN"):
        monkeypatch.setenv(k, "x")
    monkeypatch.setenv("DEFAULT_REPO", "o/r")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("LIGHTS_OUT_CONFIG", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MAX_PARALLEL_CARDS", value)
    if ok:
        assert Config.from_env(scrub_secrets=False).max_parallel_cards == int(value)
    else:
        with pytest.raises(ConfigError, match="MAX_PARALLEL_CARDS"):
            Config.from_env(scrub_secrets=False)


def test_image_has_a_user_per_slot():
    dockerfile = (ROOT / "Dockerfile").read_text()
    users = ["agent"] + [f"agent{i}" for i in range(2, MAX_PARALLEL_CARDS + 1)]
    assert all(f" {u} " in dockerfile or f" {u};" in dockerfile for u in users)


@pytest.mark.parametrize("user", ["root", "nobody", "agent; id", "agent10"])
def test_wrapper_refuses_other_users(user):
    r = subprocess.run(
        ["sh", str(ROOT / "docker/claude-as-agent"), "--version"],
        env={"PATH": "/usr/bin:/bin", "LIGHTS_OUT_AGENT_USER": user},
        capture_output=True,
        text=True,
    )
    assert r.returncode == 1 and "refusing" in r.stderr
