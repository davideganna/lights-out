"""Command line entry point: `lights-out <command>`."""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import importlib.metadata
import logging
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx

from .agents.agents import ClaudeAgents, check_claude
from .core.config import Config, ConfigError, effective_settings, ignored_repo_overrides
from .core.routing import Route
from .core.tracker import Tracker, TrackerError, make_tracker
from .integrations.alerts import Alerter
from .integrations.github import CIWaiters, GitHubClient, GitHubError
from .integrations.github_auth import GitHubAppTokenProvider, TokenProvider, provider_from_config
from .integrations.jira import JiraClient, JiraError
from .integrations.trello import TrelloClient, TrelloError
from .orchestration.followup import PRWatcher
from .orchestration.health import Heartbeat
from .orchestration.pipeline import Pipeline
from .orchestration.scheduler import Scheduler, run_until_signal, serve_reports
from .orchestration.webhooks import serve_webhooks
from .orchestration.workspace import Workspace, bootstrap_repository
from .reporting.report import write_reports
from .reporting.store import Store

# What a GitHub or GitHub App call can raise: API and transport errors, malformed responses, a bad key.
_GITHUB_ERRORS = (GitHubError, httpx.HTTPError, KeyError, ValueError)


def _workspace(cfg: Config, name: str, route: Route, provider: TokenProvider) -> Workspace:
    return Workspace(
        cfg.workspaces_dir / name,
        repo_url=route.url,
        base_branch=cfg.for_repo(route.repo).base_branch,
        github_token=lambda: provider.token_for(route.repo),
        agent_user=cfg.agent_user,
        author_name=cfg.git_author_name,
        author_email=cfg.git_author_email,
    )


def _github_factory(provider: TokenProvider, ci_waiters: CIWaiters | None = None):
    extra = {"ci_waiters": ci_waiters} if ci_waiters is not None else {}
    return lambda repo: GitHubClient(lambda: provider.token_for(repo), repo, **extra)


def apply_bot_author(cfg: Config, provider: TokenProvider) -> None:
    """With a GitHub App and no GIT_AUTHOR_* setting, commit as the App's bot user."""
    if isinstance(provider, GitHubAppTokenProvider) and not cfg.git_author_configured:
        cfg.git_author_name, cfg.git_author_email = provider.bot_identity()


def _set_bot_author(cfg: Config, provider: TokenProvider) -> bool:
    try:
        apply_bot_author(cfg, provider)
    except _GITHUB_ERRORS as e:
        print(f"GitHub App error: {e}", file=sys.stderr)
        return False
    return True


def build(cfg: Config, provider: TokenProvider) -> tuple[Tracker, Store, Scheduler]:
    tracker = make_tracker(cfg)
    store = Store(cfg.db_path)
    alerter = Alerter(cfg.alert_webhook_url, cfg.alert_events)
    heartbeat = Heartbeat()
    ci_waiters = CIWaiters()

    def slot_pipeline(user: str) -> Pipeline:
        slot_cfg = dataclasses.replace(cfg, agent_user=user)  # every slot has its own agent user
        return Pipeline(
            slot_cfg,
            tracker,
            github_factory=_github_factory(provider, ci_waiters),
            store=store,
            agents_factory=lambda transcript_dir, budget, repo_cfg: ClaudeAgents(repo_cfg, transcript_dir, budget),
            workspace_factory=lambda t, route: _workspace(slot_cfg, t.id, route, provider),
            alerter=alerter,
            heartbeat=heartbeat,
        )

    pipelines = [slot_pipeline(user) for user in cfg.agent_users()]
    pipeline = pipelines[0]
    watcher = PRWatcher(
        cfg, tracker, store, _github_factory(provider, ci_waiters), revise=pipeline.revise, alerter=alerter
    )
    scheduler = Scheduler(
        cfg,
        tracker,
        store,
        pipeline,
        heartbeat,
        alerter=alerter,
        pr_watcher=watcher,
        ci_waiters=ci_waiters,
        pipelines=pipelines,
    )
    return tracker, store, scheduler


def missing_agent_users(cfg: Config) -> list[str]:
    """Agent users that MAX_PARALLEL_CARDS needs but this system doesn't have."""
    import pwd

    missing = []
    for user in cfg.agent_users():
        try:
            if user:
                pwd.getpwnam(user)
        except KeyError:
            missing.append(user)
    return missing


def _targets(cfg: Config) -> list[tuple[str, str]]:
    """(label, repo) for every repository lights-out may work on."""
    targets = sorted(cfg.repo_labels.items())
    if cfg.default_repo:
        targets.append(("default", cfg.default_repo))
    return targets


def _route_for(cfg: Config, name: str) -> Route:
    """Resolve a bootstrap target given as a label or as owner/repo."""
    if name.lower() in cfg.repo_labels:
        return Route(label=name.lower(), repo=cfg.repo_labels[name.lower()])
    for label, repo in _targets(cfg):
        if repo.lower() == name.lower():
            return Route(label=label, repo=repo)
    raise ConfigError(f"{name!r} is not in REPO_LABELS or DEFAULT_REPO")


def _warn_if_open_board(cfg: Config) -> None:
    if not cfg.allowed_members:
        logging.warning("ALLOWED_MEMBERS is empty: any member of the Trello board can queue work")


def _doctor_branch_protection(github: GitHubClient, branch: str) -> bool:
    """Print the branch protection lines for one repository; return False on a problem."""
    try:
        bp = github.branch_protection(branch)
    except Exception as e:  # noqa: BLE001
        print(f"  branch protection: FAILED: {e}")
        return False
    if not bp.readable:
        print(
            f"  branch protection: WARNING: could not read protection for {branch} "
            "(token lacks Administration: read); check it by hand"
        )
        return True
    if not bp.protected:
        print(f"  branch protection: MISSING on {branch}")
        return False
    ok = True
    if not bp.required_checks:
        ok = False
        print(f"  branch protection: no required status checks on {branch}")
    if bp.force_pushes_allowed:
        ok = False
        print(f"  branch protection: force pushes allowed on {branch}")
    if ok:
        kind = "" if bp.classic else "rulesets; "
        print(f"  branch protection: OK ({kind}required checks: {', '.join(bp.required_checks)})")
    if bp.classic and not bp.enforce_admins:
        print(
            "  branch protection: WARNING: admins are not included (enforce_admins off); "
            "an admin token can bypass the rules"
        )
    if bp.rulesets:
        print(
            "  branch protection: WARNING: rulesets' bypass actors can't be read with this token; "
            "make sure nobody can bypass them"
        )
    return ok


def _doctor_key_file_warnings(cfg: Config) -> None:
    try:
        st = os.stat(cfg.github_app_private_key_file)
    except OSError:
        return
    if st.st_mode & 0o077:
        print(
            f"GitHub App key: WARNING: {cfg.github_app_private_key_file} is accessible to group or others; "
            "chmod 600 it so the agent user can't read it"
        )
    if cfg.agent_user:
        try:
            import pwd

            if pwd.getpwnam(cfg.agent_user).pw_uid == st.st_uid:
                print(
                    f"GitHub App key: WARNING: {cfg.github_app_private_key_file} is owned by {cfg.agent_user}; "
                    "chown it to root so the agent can't read it"
                )
        except (KeyError, ImportError):
            pass


def _doctor_app_repo(provider: GitHubAppTokenProvider, label: str, repo_name: str, branch: str) -> bool:
    """App-mode checks for one repository; return False on a problem."""
    try:
        if not provider.is_installed(repo_name):
            print(f"GitHub [{label}]: {repo_name} App not installed")
            return False
        github = GitHubClient(lambda: provider.token_for(repo_name), repo_name)
        full_name, _push, default_branch = github.repo_access()
        can_push = provider.permissions(repo_name).get("contents") == "write"
        print(f"GitHub [{label}]: {full_name} (push={can_push}, default={default_branch})")
        ok = True
        if not can_push:
            ok = False
            print("  App cannot push to this repository (Contents: write missing)")
        return _doctor_branch_protection(github, branch) and ok
    except _GITHUB_ERRORS as e:
        print(f"GitHub [{label}]: {repo_name} FAILED: {e}")
        return False


def _doctor_jira_transitions(cfg: Config, tracker: Tracker) -> None:
    """Information only: the statuses reachable from one issue in the ready status."""
    try:
        issues = tracker.cards_in(cfg.lists.ready)
        if not issues:
            print(f"  no issue in {cfg.lists.ready!r}: transitions not checked")
            return
        if not isinstance(tracker, JiraClient):
            return
        jira: JiraClient = tracker
        reachable = jira.transitions(issues[0].id)
        print(f"  transitions reachable from {issues[0].id} ({cfg.lists.ready}): {sorted(reachable)}")
    except (TrackerError, httpx.HTTPError, KeyError) as e:
        print(f"  transitions not checked: {e}")


def _trello_client(cfg: Config) -> TrelloClient:
    return TrelloClient(cfg.trello_api_key, cfg.trello_token, cfg.trello_board_id)


def cmd_webhooks(cfg: Config, action: str, client: TrelloClient | None = None) -> int:
    if cfg.tracker != "trello":
        print("Webhooks support Trello only for now.", file=sys.stderr)
        return 2
    if action in ("register", "delete") and not cfg.public_url:
        print("Set PUBLIC_URL (the externally reachable base URL) first.", file=sys.stderr)
        return 2
    client = client or _trello_client(cfg)
    url = cfg.webhook_callback_url
    try:
        hooks = client.webhooks()
        mine = [h for h in hooks if h.get("callbackURL") == url]
        if action == "list":
            if not hooks:
                print("No webhooks")
            for h in hooks:
                print(f"{h.get('id')}  {h.get('idModel')}  {h.get('callbackURL')}  active={h.get('active')}")
        elif action == "register":
            if mine:
                client.update_webhook(mine[0]["id"], url, cfg.trello_board_id)
                print(f"Updated webhook {mine[0]['id']} -> {url}")
            else:
                created = client.create_webhook(url, cfg.trello_board_id)
                print(f"Created webhook {(created or {}).get('id')} -> {url}")
        elif action == "delete":
            if not mine:
                print(f"No webhook for {url}")
            for h in mine:
                client.delete_webhook(h["id"])
                print(f"Deleted webhook {h['id']} ({url})")
    except (TrelloError, httpx.HTTPError) as e:
        print(f"Webhooks: FAILED: {e}", file=sys.stderr)
        return 1
    return 0


def _doctor_webhooks(cfg: Config, client: TrelloClient | None = None) -> bool:
    if not cfg.webhook_port:
        print(f"Webhooks: off (polling every {cfg.poll_seconds}s)")
        return True
    ok = True
    print(f"Webhooks: port {cfg.webhook_port}, PUBLIC_URL {cfg.public_url or 'NOT SET'}")
    if not cfg.public_url:
        ok = False
    if cfg.trello_api_secret:
        print("  TRELLO_API_SECRET: set")
    else:
        ok = False
        print("  TRELLO_API_SECRET: NOT SET")
    if cfg.github_webhook_secret:
        print("  GITHUB_WEBHOOK_SECRET: set")
    else:
        print("  GITHUB_WEBHOOK_SECRET: not set (GitHub webhooks off)")
    try:
        client = client or _trello_client(cfg)
        mine = [h for h in client.webhooks() if h.get("callbackURL") == cfg.webhook_callback_url]
    except (TrelloError, httpx.HTTPError) as e:
        print(f"Webhooks: FAILED: {e}")
        return False
    if not mine:
        print("Webhooks: MISSING, run `lights-out webhooks register`")
        return False
    if not any(h.get("active") for h in mine):
        print("Webhooks: INACTIVE, run `lights-out webhooks register`")
        return False
    print(f"Webhooks: OK ({cfg.webhook_callback_url})")
    return ok


def cmd_doctor(cfg: Config, provider: TokenProvider | None = None, webhook_client: TrelloClient | None = None) -> int:
    ok = True
    provider = provider or provider_from_config(cfg)
    tracker = make_tracker(cfg)
    try:
        names = tracker.list_ids(refresh=True)
        missing = [n for n in cfg.lists.all() if n not in names]
        if cfg.tracker == "jira":
            print(f"Jira: auth OK as {tracker.me()}; project {cfg.jira_project_key} statuses = {sorted(names)}")
            if missing:
                ok = False
                print(
                    f"  missing statuses {missing}: add them to the project's workflow "
                    "(see the docs, Configuration → Jira)"
                )
            _doctor_jira_transitions(cfg, tracker)
        else:
            print(f"Trello: board OK, lists = {sorted(names)}")
            if missing:
                ok = False
                print(f"  missing lists {missing}: run `lights-out setup-board`")
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"{'Jira' if cfg.tracker == 'jira' else 'Trello'}: FAILED: {e}")
    app = provider if isinstance(provider, GitHubAppTokenProvider) else None
    if app is None:
        print("GitHub auth: personal token")
    else:
        try:
            print(f"GitHub auth: App {app.slug()} (id {app.app_id})")
        except _GITHUB_ERRORS as e:
            ok = False
            print(f"GitHub auth: App FAILED: {e}")
        _doctor_key_file_warnings(cfg)
    for label, repo_name in _targets(cfg):
        if app is not None:
            ok = _doctor_app_repo(app, label, repo_name, cfg.for_repo(repo_name).base_branch) and ok
            continue
        github = _github_factory(provider)(repo_name)
        try:
            full_name, push, default_branch = github.repo_access()
            print(f"GitHub [{label}]: {full_name} (push={push}, default={default_branch})")
            if not push:
                ok = False
                print("  token cannot push to this repository")
            ok = _doctor_branch_protection(github, cfg.for_repo(repo_name).base_branch) and ok
        except Exception as e:  # noqa: BLE001
            ok = False
            print(f"GitHub [{label}]: {repo_name} FAILED: {e}")
    if cfg.allowed_members:
        print("Allowed members: " + ", ".join(f"@{m}" for m in cfg.allowed_members))
    else:
        print("Allowed members: WARNING: ALLOWED_MEMBERS is empty, any board member can queue work")
    if cfg.alert_webhook_url:
        print(f"Alerts: webhook set (events: {', '.join(cfg.alert_events)})")
    else:
        print("Alerts: off (ALERT_WEBHOOK_URL is empty)")
    ok = _doctor_webhooks(cfg, webhook_client) and ok
    try:
        model = check_claude(cfg)
        print(f"Claude: OK (model {model})")
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"Claude: FAILED: {e}")
    print("OK" if ok else "Problems found")
    return 0 if ok else 1


def setup_board(cfg: Config) -> tuple[list[str], list[str]]:
    """Create the missing Trello lists and repository labels; returns (lists, labels) created."""
    tracker = make_tracker(cfg)
    return tracker.ensure_lists(cfg.lists.all()), tracker.ensure_labels(sorted(cfg.repo_labels))


def bootstrap(cfg: Config, label: str, repo: str, provider: TokenProvider | None = None) -> bool:
    """Give an empty repository its first commit; False if it already has commits."""
    if provider is None:
        provider = provider_from_config(cfg)
        apply_bot_author(cfg, provider)
    return bootstrap_repository(_workspace(cfg, "_bootstrap", Route(label=label, repo=repo), provider))


def cmd_init(args: argparse.Namespace) -> int:
    from .setup_wizard import default_services, run_wizard

    return run_wizard(Path(args.out), args.force, services=default_services(setup_board, bootstrap))


def cmd_test_alert(cfg: Config, alerter: Alerter | None = None) -> int:
    if not cfg.alert_webhook_url:
        print("ALERT_WEBHOOK_URL is not set")
        return 1
    alerter = alerter or Alerter(cfg.alert_webhook_url, cfg.alert_events)
    if alerter.post("lights-out: test alert"):
        print("Test alert sent.")
        return 0
    print("Test alert FAILED (see the warning above).")
    return 1


def cmd_eval(args: argparse.Namespace) -> int:
    from .eval.runner import eval_config, run_eval
    from .eval.tasks import TaskError, load_tasks

    eval_dir = Path.cwd() / "eval"
    sample_repo, tasks_dir = eval_dir / "sample-repo", eval_dir / "tasks"
    if not sample_repo.is_dir() or not tasks_dir.is_dir():
        print(f"Evaluation files not found: expected {sample_repo} and {tasks_dir}", file=sys.stderr)
        return 2
    ids = [t.strip() for t in args.tasks.split(",") if t.strip()] if args.tasks else None
    try:
        tasks = load_tasks(tasks_dir, ids)
    except TaskError as e:
        print(f"Task error: {e}", file=sys.stderr)
        return 2
    if not tasks:
        print(f"No tasks found in {tasks_dir}", file=sys.stderr)
        return 2
    out_dir = Path(args.out) if args.out else Path("eval-results") / datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    try:
        cfg = eval_config(out_dir.resolve())
    except ConfigError as e:
        print(f"Configuration error: {e}", file=sys.stderr)
        return 2
    asyncio.run(run_eval(tasks, cfg, sample_repo, repeat=args.repeat, max_usd=args.max_usd))
    from .eval.report import write_report

    print(f"Results: {cfg.data_dir / 'results.json'}")
    write_report([cfg.data_dir / "results.json"], markdown_path=cfg.data_dir / "report.md")
    print(f"Report: {cfg.data_dir / 'report.md'}")
    return 0


def cmd_eval_report(args: argparse.Namespace) -> int:
    from .eval.report import ReportError, write_report

    try:
        return write_report(
            [Path(p) for p in args.results],
            Path(args.baseline) if args.baseline else None,
            Path(args.markdown) if args.markdown else None,
        )
    except ReportError as e:
        print(f"Report error: {e}", file=sys.stderr)
        return 2


def cmd_egress_proxy(args: argparse.Namespace) -> int:
    from .integrations.egress import parse_allow, parse_relay, serve

    try:
        allow = parse_allow(os.environ.get("EGRESS_ALLOW", ""))
        relays = [parse_relay(r) for r in args.relay]
    except ValueError as e:
        print(f"Configuration error: {e}", file=sys.stderr)
        return 2
    asyncio.run(serve(allow, relays))
    return 0


def cmd_config() -> int:
    try:
        rows = effective_settings()
    except ConfigError as e:
        print(f"Configuration error: {e}", file=sys.stderr)
        return 2
    for key, value, source in rows:
        print(f"{key} = {value}  [{source}]")
    ignored = ignored_repo_overrides(os.environ)
    if ignored is not None:
        print(
            f"Warning: REPO_LABELS is set, so the per-repository overrides in {ignored} are ignored",
            file=sys.stderr,
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lights-out")
    parser.add_argument("--version", action="version", version=f"%(prog)s {importlib.metadata.version('lights-out')}")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run", help="daemon: process cards as soon as they are queued, serve reports")
    sub.add_parser("run-once", help="process every Queued card now, then exit")
    sub.add_parser("doctor", help="check the tracker (Trello or Jira), GitHub (incl. branch protection) and Claude")
    sub.add_parser("test-alert", help="send a test message to ALERT_WEBHOOK_URL")
    wh = sub.add_parser("webhooks", help="manage the Trello webhook for this board (hosted mode)")
    wh.add_argument("action", choices=["register", "list", "delete"])
    sub.add_parser("setup-board", help="create missing Trello lists and repository labels")
    boot = sub.add_parser("bootstrap", help="give an empty repository its first commit (CI, Makefile, CLAUDE.md)")
    boot.add_argument("repo", help="repository label or owner/repo (must be in REPO_LABELS or DEFAULT_REPO)")
    ev = sub.add_parser("eval", help="run the pipeline on sample tickets and check the results (costs real money)")
    ev.add_argument("--tasks", default="", help="comma-separated task ids (default: all)")
    ev.add_argument("--repeat", type=int, default=1, help="runs per task (default 1)")
    ev.add_argument("--out", default="", help="output directory (default eval-results/<UTC timestamp>)")
    ev.add_argument("--max-usd", type=float, default=30.0, help="stop before a task once this much is spent")
    er = sub.add_parser("eval-report", help="metrics from eval results, optionally compared with a baseline")
    er.add_argument("results", nargs="+", help="results.json file(s) or folder(s) containing one")
    er.add_argument("--baseline", default="", help="results.json (or folder) to compare with; exit 1 on a regression")
    er.add_argument("--markdown", default="", help="write a Markdown report to this file")
    init = sub.add_parser("init", help="interactive setup: check credentials, write .env and lights-out.yaml")
    init.add_argument("--out", default=".", help="directory for .env and lights-out.yaml (default: current)")
    init.add_argument("--force", action="store_true", help="overwrite existing files")
    sub.add_parser("config", help="print the effective configuration and where each value comes from")
    egress = sub.add_parser("egress-proxy", help="HTTPS proxy that only reaches allowed hosts (own container)")
    egress.add_argument("--relay", action="append", default=[], metavar="PORT=HOST:PORT", help="forward inbound port")
    sub.add_parser("report", help="regenerate today's HTML report")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if args.command == "eval":  # needs no Trello or GitHub configuration
        return cmd_eval(args)
    if args.command == "eval-report":
        return cmd_eval_report(args)
    if args.command == "init":  # runs before any configuration exists
        return cmd_init(args)
    if args.command == "egress-proxy":  # must hold no credentials
        return cmd_egress_proxy(args)
    if args.command == "config":  # needs no credentials
        return cmd_config()
    try:
        cfg = Config.from_env()
    except ConfigError as e:
        print(f"Configuration error: {e}", file=sys.stderr)
        return 2

    try:
        provider = provider_from_config(cfg)
    except OSError as e:
        print(f"Configuration error: cannot read the GitHub App key: {e.strerror}", file=sys.stderr)
        return 2
    if args.command == "doctor":
        return cmd_doctor(cfg, provider)
    if args.command == "test-alert":
        return cmd_test_alert(cfg)
    if args.command == "webhooks":
        return cmd_webhooks(cfg, args.action)
    if args.command == "setup-board":
        try:
            created, labels = setup_board(cfg)
        except JiraError as e:
            print(str(e), file=sys.stderr)
            return 1
        print(f"Created lists: {created}" if created else "All lists already exist.")
        if cfg.tracker == "jira":
            print("Jira labels are free-form; nothing to create.")
        else:
            print(f"Created labels: {labels}" if labels else "All repository labels already exist.")
        return 0
    if args.command == "bootstrap":
        try:
            route = _route_for(cfg, args.repo)
        except ConfigError as e:
            print(f"Configuration error: {e}", file=sys.stderr)
            return 2
        if not _set_bot_author(cfg, provider):
            return 2
        done = bootstrap(cfg, route.label, route.repo, provider)
        print("Pushed the initial commit." if done else "Repository already has commits; nothing to do.")
        return 0

    if args.command in ("run", "run-once") and not _set_bot_author(cfg, provider):
        return 2
    if args.command in ("run", "run-once") and (missing := missing_agent_users(cfg)):
        print(
            f"Configuration error: MAX_PARALLEL_CARDS={cfg.max_parallel_cards} needs the users {', '.join(missing)}",
            file=sys.stderr,
        )
        return 2
    tracker, store, scheduler = build(cfg, provider)
    if args.command == "report":
        print(write_reports(store, cfg.reports_dir, datetime.now().date().isoformat(), runs_dir=cfg.runs_dir))
        return 0
    if args.command == "run-once":
        asyncio.run(run_until_signal(scheduler.run_now(), stop=scheduler.stop))
        return 0
    if args.command == "run":
        _warn_if_open_board(cfg)
        serve_reports(cfg, scheduler.heartbeat)
        if cfg.webhook_port:
            serve_webhooks(
                cfg,
                scheduler.wake,
                on_pr_event=scheduler.wake_pr_watcher,
                on_ci_done=scheduler.ci_waiters.notify,
            )
        asyncio.run(run_until_signal(scheduler.run_forever(), stop=scheduler.stop))
    return 0


if __name__ == "__main__":
    sys.exit(main())
