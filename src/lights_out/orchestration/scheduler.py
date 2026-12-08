"""Queue watcher: as soon as a card lands in the Queued column, process it.

By default the watcher polls the Queued column every POLL_SECONDS (default 15 s):
one cheap API call per poll, nothing exposed to the internet. Optionally (hosted
mode) the webhook listener calls `Scheduler.wake()` so a board change is seen
immediately; polling stays as the fallback. Cards are processed top first, one at
a time, or with MAX_PARALLEL_CARDS > 1 up to that many at once: each in its own
thread and event loop (the pipeline has blocking stages), with its own Pipeline
whose agent user and workspace no other card shares.
"""

from __future__ import annotations

import asyncio
import functools
import http.server
import io
import json
import logging
import re
import signal
import sys
import threading
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import httpx

from ..core.config import Config
from ..core.tracker import Tracker, TrackerError
from ..integrations.alerts import NullAlerter
from ..integrations.github import GitHubError
from ..reporting.report import TRANSCRIPT_RE, write_reports
from ..reporting.store import Store
from .followup import FOLLOWUP_ERRORS, PRWatcher
from .health import Heartbeat
from .pipeline import MAX_ATTEMPTS_PER_DAY, Pipeline, today

log = logging.getLogger(__name__)


class Scheduler:
    def __init__(
        self,
        cfg: Config,
        tracker: Tracker,
        store: Store,
        pipeline: Pipeline,
        heartbeat: Heartbeat | None = None,
        alerter=None,
        *,
        pr_watcher: PRWatcher | None = None,
        ci_waiters=None,
        pipelines: list[Pipeline] | None = None,
    ):
        self.ci_waiters = ci_waiters
        self.alerter = alerter or NullAlerter()
        self._budget_alerted_day: str | None = None
        self.cfg = cfg
        self.pr_watcher = pr_watcher
        self.tracker = tracker
        self.store = store
        self.pipeline = pipeline
        # One pipeline per parallel slot (slot 0 is `pipeline`, which also runs PR revisions).
        self.pipelines = pipelines or [pipeline]
        self.heartbeat = heartbeat if heartbeat is not None else Heartbeat()
        self.stop = threading.Event()  # set by run_until_signal: finish the current card, take no more
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake: asyncio.Event | None = None
        self._skipped: set[str] = set()  # cards already reported as over the attempt limit

    def recover(self) -> None:
        """Runs still marked 'running' were cut off by a crash or restart: put their cards back."""
        for run in self.store.running():
            log.warning("Recovering interrupted run #%s (card #%s)", run.id, run.card_short_id)
            revision = self.store.revision_of(run.id)
            if revision is not None:
                self._recover_revision(run, *revision)
                continue
            self.store.finish(
                run.id,
                status="interrupted",
                cost_usd=run.cost_usd,
                error=f"Interrupted during stage '{run.stage}' (process restarted).",
            )
            try:
                self.tracker.comment(
                    run.card_id, "🤖 **lights-out** was interrupted while working on this; it will retry."
                )
                self.tracker.move(run.card_id, self.cfg.lists.ready)
            except Exception:  # noqa: BLE001
                log.exception("Could not move card %s back", run.card_id)
            write_reports(self.store, self.cfg.reports_dir, run.day, runs_dir=self.cfg.runs_dir)

    def _recover_revision(self, run, repo: str, number: int) -> None:
        """A revision of an open PR was cut off: the PR stays open (the card must not be re-run from scratch)."""
        pr_url = f"https://github.com/{repo}/pull/{number}"
        error = f"Interrupted during stage '{run.stage}' (process restarted)."
        self.store.finish(run.id, status="pr_open", cost_usd=run.cost_usd, pr_url=pr_url, error=error)
        text = (
            "🤖 **lights-out** was interrupted while revising this PR (run "
            f"#{run.id}); the branch may already have been updated. A human needs to take a look."
        )
        try:
            self.tracker.comment(run.card_id, text)
            self.tracker.move(run.card_id, self.cfg.lists.pr_opened)
            self.pipeline.github_factory(repo).comment_pr(number, text)
        except (TrackerError, GitHubError, httpx.HTTPError):
            log.exception("Could not report the interrupted revision of %s", pr_url)
        write_reports(self.store, self.cfg.reports_dir, run.day, runs_dir=self.cfg.runs_dir)

    def next_card(self, day: str, busy: set[str] = frozenset()):
        for card in self.tracker.cards_in(self.cfg.lists.ready):
            if card.id in busy:  # being processed already (it stays in Queued until triage)
                continue
            if self.store.attempts(card.id, day) < MAX_ATTEMPTS_PER_DAY:
                return card
            if card.id not in self._skipped:
                self._skipped.add(card.id)
                log.warning("Card #%s already attempted %d times today; skipping", card.short_id, MAX_ATTEMPTS_PER_DAY)
                self.tracker.comment(
                    card.id,
                    f"🤖 **lights-out** already tried this card {MAX_ATTEMPTS_PER_DAY} "
                    "times today, so it won't pick it up again until tomorrow.",
                )
        return None

    def budget_left(self, day: str) -> float:
        return self.cfg.max_day_usd - self.store.day_cost(day)

    def _affordable(self, day: str, reserved: float = 0.0) -> float | None:
        """The budget left for a new card (after what running cards may still spend), or None if too little."""
        left = self.budget_left(day) - reserved
        if left >= 0.5:
            return left
        if self.budget_left(day) >= 0.5:
            return None  # the running cards hold the rest; wait for one to finish
        log.info("Daily budget of $%.2f reached; queued cards wait until tomorrow", self.cfg.max_day_usd)
        if self._budget_alerted_day != day:
            self._budget_alerted_day = day
            self.alerter.send(
                "budget",
                f"lights-out: daily budget of ${self.cfg.max_day_usd:.2f} (MAX_DAY_USD) reached; "
                "queued cards wait until tomorrow.",
            )
        return None

    def _ticket_cap(self) -> float:
        """The most one card may spend, over every repository's MAX_TICKET_USD."""
        repos = {*self.cfg.repo_labels.values(), self.cfg.default_repo} - {""}
        return max([self.cfg.max_ticket_usd, *(self.cfg.for_repo(r).max_ticket_usd for r in repos)])

    async def work_once(self) -> bool:
        """Process the next queued card. Returns False when there is nothing (affordable) to do."""
        self.heartbeat.beat()
        day = today()
        left = self._affordable(day)
        if left is None:
            return False
        card = self.next_card(day)
        if card is None:
            return False
        log.info("Picked up card #%s: %s", card.short_id, card.title)
        outcome = await self.pipeline.process(card, day, budget_usd=left)
        log.info("Card #%s → %s", card.short_id, outcome.status)
        write_reports(self.store, self.cfg.reports_dir, day, runs_dir=self.cfg.runs_dir)
        return True

    async def _startup_pr_check(self) -> None:
        if self.pr_watcher is None:
            return
        try:
            await self.pr_watcher.check_now()
        except (*FOLLOWUP_ERRORS, OSError):  # a follow-up problem must not stop the service
            log.exception("PR follow-up error")

    async def run_now(self) -> None:
        """Process everything currently queued, then exit."""
        self.recover()
        await self._startup_pr_check()
        while not self.stop.is_set() and await self.work_once():
            pass
        write_reports(self.store, self.cfg.reports_dir, today(), runs_dir=self.cfg.runs_dir)

    def wake_pr_watcher(self) -> None:
        """Have the PR watcher run at the next idle moment. Safe from any thread."""
        if self.pr_watcher is not None:
            self.pr_watcher.mark_due()
            self.wake()

    def wake(self) -> None:
        """End the idle wait now. Safe to call from any thread; does nothing before run_forever."""
        loop, event = self._loop, self._wake
        if loop is None or event is None:
            return
        try:
            loop.call_soon_threadsafe(event.set)
        except RuntimeError:  # loop already closed
            pass

    async def _idle(self) -> None:
        assert self._wake is not None
        try:
            await asyncio.wait_for(self._wake.wait(), timeout=self.cfg.poll_seconds)
        except TimeoutError:
            pass
        self._wake.clear()

    def _alert_error(self, where: str, e: BaseException | None = None) -> None:
        e = e if e is not None else sys.exc_info()[1]
        lines = str(e).strip().splitlines()
        self.alerter.send(
            "error",
            f"lights-out: unexpected error in {where}: {type(e).__name__}: {lines[0] if lines else ''}",
        )

    async def run_forever(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        self.recover()
        await self._startup_pr_check()
        write_reports(self.store, self.cfg.reports_dir, today(), runs_dir=self.cfg.runs_dir)
        log.info("Watching '%s' every %ds", self.cfg.lists.ready, self.cfg.poll_seconds)
        self.alerter.send("lifecycle", f"lights-out: service started, watching '{self.cfg.lists.ready}'.")
        try:
            if len(self.pipelines) > 1:
                await self._run_parallel()
                return
            while not self.stop.is_set():
                try:
                    worked = await self.work_once()
                except Exception:  # noqa: BLE001 - keep the watcher alive (e.g. a Trello outage)
                    log.exception("Watcher error")
                    self._alert_error("the scheduler loop")
                    worked = False
                if not worked and self.pr_watcher is not None and not self.stop.is_set():
                    try:
                        await self.pr_watcher.maybe_check()  # no card in progress: follow up on held PRs
                    except Exception:  # noqa: BLE001 - a follow-up problem must not stop the queue watcher
                        log.exception("PR follow-up error")
                if not worked and not self.stop.is_set():  # after a card, check the queue again straight away
                    await self._idle()
        finally:
            if self.stop.is_set():
                self.alerter.send("lifecycle", "lights-out: service stopping (shutdown requested).")

    async def _run_parallel(self) -> None:
        """Keep up to len(self.pipelines) cards in progress. On stop, finish the running cards and take no
        more; on cancellation (SIGTERM), cancel them too, as the sequential loop does with its one card."""
        workers: dict[int, CardWorker] = {}  # slot -> worker
        try:
            while not self.stop.is_set() or workers:
                self.heartbeat.beat()
                for slot, worker in list(workers.items()):
                    if not worker.thread.is_alive():
                        del workers[slot]
                        self._finished(worker)
                if not self.stop.is_set():
                    try:
                        self._fill(workers)
                    except Exception:  # noqa: BLE001 - keep the watcher alive (e.g. a Trello outage)
                        log.exception("Watcher error")
                        self._alert_error("the scheduler loop")
                if not workers and self.pr_watcher is not None and not self.stop.is_set():
                    try:
                        await self.pr_watcher.maybe_check()  # no card in progress: follow up on held PRs
                    except Exception:  # noqa: BLE001 - a follow-up problem must not stop the queue watcher
                        log.exception("PR follow-up error")
                if workers or not self.stop.is_set():
                    await self._idle()  # a finished card wakes it
        except asyncio.CancelledError:
            for worker in workers.values():
                worker.cancel()
            for worker in workers.values():
                await asyncio.to_thread(worker.thread.join)
                self._finished(worker)
            raise

    def _fill(self, workers: dict[int, CardWorker]) -> None:
        day = today()
        while len(workers) < len(self.pipelines):
            left = self._affordable(day, reserved=sum(w.budget_usd for w in workers.values()))
            if left is None:
                return
            card = self.next_card(day, busy={w.card.id for w in workers.values()})
            if card is None:
                return
            slot = next(i for i in range(len(self.pipelines)) if i not in workers)
            budget = min(left, self._ticket_cap())
            log.info("Picked up card #%s (slot %d): %s", card.short_id, slot + 1, card.title)
            worker = CardWorker(self.pipelines[slot].process(card, day, budget_usd=budget), card, budget, self.wake)
            workers[slot] = worker
            worker.start()

    def _finished(self, worker: CardWorker) -> None:
        if worker.error is not None:
            log.error("Card #%s: %s", worker.card.short_id, worker.error, exc_info=worker.error)
            self._alert_error(f"card #{worker.card.short_id}", worker.error)
        elif worker.outcome is not None:
            log.info("Card #%s → %s", worker.card.short_id, worker.outcome.status)
        write_reports(self.store, self.cfg.reports_dir, today(), runs_dir=self.cfg.runs_dir)


class CardWorker:
    """Runs one card's pipeline in its own thread and event loop, so blocking stages (checks, CI waits)
    of one card don't hold up the others."""

    def __init__(self, coro: Coroutine[Any, Any, Any], card, budget_usd: float, on_done: Callable[[], None]):
        self.card = card
        self.budget_usd = budget_usd  # reserved from the daily budget while the card runs
        self.outcome = None
        self.error: BaseException | None = None
        self._coro = coro
        self._on_done = on_done
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None
        self._cancelled = False
        self.thread = threading.Thread(target=self._run, name=f"card-{card.short_id}", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def cancel(self) -> None:
        """Cancel the card at its next await (the pipeline puts it back in the queue). Safe from any thread."""
        with self._lock:
            self._cancelled = True
            if self._loop is not None and self._task is not None:
                self._loop.call_soon_threadsafe(self._task.cancel)

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        try:
            with self._lock:
                self._loop, self._task = loop, loop.create_task(self._coro)
                if self._cancelled:
                    self._task.cancel()
            try:
                self.outcome = loop.run_until_complete(self._task)
            except asyncio.CancelledError:
                pass
            except BaseException as e:  # noqa: BLE001 - reported by the scheduler
                self.error = e
        finally:
            with self._lock:
                self._loop = None
            loop.close()
            self._on_done()


async def run_until_signal(
    coro: Coroutine[Any, Any, Any],
    signals=(signal.SIGTERM, signal.SIGINT),
    stop: threading.Event | None = None,
) -> bool:
    """Run `coro`; on SIGTERM/SIGINT set `stop`, cancel it and return True.

    Returns False if the coroutine finished without a stop request. The plain Python
    signal handler sets `stop` immediately, even while the loop is blocked in a synchronous
    stage (checks, delivery), so the coroutine can see the request as soon as that stage
    returns; the cancellation itself lands at the next await.
    """
    stop = stop if stop is not None else threading.Event()
    loop = asyncio.get_running_loop()
    task = asyncio.ensure_future(coro)

    def on_signal(signum, frame) -> None:
        stop.set()
        loop.call_soon_threadsafe(task.cancel)

    previous = {sig: signal.signal(sig, on_signal) for sig in signals}
    try:
        await task
    except asyncio.CancelledError:
        log.info("Shutdown requested; stopped cleanly")
        return True
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    if stop.is_set():
        log.info("Shutdown requested; stopped cleanly")
    return stop.is_set()


_TRANSCRIPT_PATH = re.compile(r"^/runs/([0-9]+)/([^/]+)$")


def resolve_transcript(runs_dir: Path, raw_path: str) -> Path | None:
    """Map a raw (still percent-encoded) request path to a transcript file, or None (-> 404)."""
    path = raw_path.split("#", 1)[0].split("?", 1)[0]
    m = _TRANSCRIPT_PATH.fullmatch(path)
    if not m or not TRANSCRIPT_RE.fullmatch(m.group(2)):
        return None
    root = runs_dir.resolve()
    target = (runs_dir / m.group(1) / m.group(2)).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        return None
    return target


class _DashboardHandler(http.server.SimpleHTTPRequestHandler):
    """Serves the dashboard from `directory` and agent transcripts from `runs_dir` under /runs/."""

    def __init__(self, *args, runs_dir: Path, heartbeat: Heartbeat, stale_s: int, **kwargs) -> None:
        self.runs_dir = runs_dir
        self.heartbeat = heartbeat
        self.stale_s = stale_s
        super().__init__(*args, **kwargs)

    def log_message(self, *args) -> None:
        pass

    def send_head(self):
        path = self.path
        if path.split("#", 1)[0].split("?", 1)[0] == "/healthz":
            status, body = self.heartbeat.snapshot(self.stale_s)
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            return io.BytesIO(data)
        if not (path == "/runs" or path.startswith("/runs/")):
            return super().send_head()
        target = resolve_transcript(self.runs_dir, path)
        if target is None:
            self.send_error(404)
            return None
        try:
            f = target.open("rb")
        except OSError:
            self.send_error(404)
            return None
        size = target.stat().st_size
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(size))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        return f


def build_server(
    cfg: Config, host: str = "0.0.0.0", heartbeat: Heartbeat | None = None
) -> http.server.ThreadingHTTPServer:
    # 0.0.0.0 is for the container; the compose port mapping restricts it to localhost on the host.
    handler = functools.partial(
        _DashboardHandler,
        directory=str(cfg.reports_dir),
        runs_dir=cfg.runs_dir,
        heartbeat=heartbeat or Heartbeat(),
        stale_s=cfg.health_stale_s,
    )
    return http.server.ThreadingHTTPServer((host, cfg.report_port), handler)


def serve_reports(cfg: Config, heartbeat: Heartbeat | None = None) -> threading.Thread:
    server = build_server(cfg, heartbeat=heartbeat)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    log.info("Reports at http://localhost:%d/", cfg.report_port)
    return thread
