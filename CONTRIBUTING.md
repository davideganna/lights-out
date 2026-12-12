# Contributing

Bug reports and pull requests are welcome. For anything larger than a fix, open an issue first so we can agree on
the approach. Report vulnerabilities privately, see [SECURITY.md](SECURITY.md).

## Development

- `make check` runs ruff and the tests, exactly as CI does. It needs Python 3.11 or newer and creates a `.venv`.
- Without a local Python:
  `docker build -f docker/Dockerfile.test -t lights-out-test . && docker run --rm lights-out-test`
- Tests are deterministic and need no network, credentials or Claude calls.
- `make fmt` formats the code.
- Documentation is in `docs/`: preview it with `pip install ".[docs]" && mkdocs serve`.
- Maintainers: see [RELEASING.md](RELEASING.md) to publish a version.

## Where things are

| Module (in `src/lights_out/`) | Role |
|---|---|
| `cli.py` | command-line entry point |
| `setup_wizard.py` | `lights-out init`: interactive setup (checks credentials, writes `.env` and `lights-out.yaml`) |
| `core/config.py` | env-based configuration, secret scrubbing |
| `core/models.py` | ticket and comment data models |
| `core/tracker.py` | the `Tracker` protocol the pipeline, scheduler, PR watcher and CLI depend on |
| `integrations/trello.py` | board adapter (cards, comments, moves) |
| `integrations/jira.py` | Jira Cloud adapter (issues, comments, status transitions) |
| `integrations/github.py` | PRs, CI polling, merge |
| `integrations/github_auth.py` | GitHub credentials: personal token or GitHub App installation tokens |
| `integrations/alerts.py` | alert messages to `ALERT_WEBHOOK_URL` |
| `orchestration/workspace.py` | clone/branch/commit/push, runs checks as the agent user, bootstraps empty repos |
| `agents/agents.py` / `agents/prompts.py` | triage, coder and reviewer agents (Claude Agent SDK) |
| `agents/risk.py` | deterministic risk flags: diff changes that weaken tests or CI |
| `core/routing.py` | card label → repository |
| `orchestration/pipeline.py` | one card end to end |
| `orchestration/policy.py` | merge policy: does a change need a human before merging (pure, no I/O) |
| `orchestration/followup.py` | PR watcher: merge on approval, sync hand merges and closes, PR revisions |
| `orchestration/webhooks.py` | optional Trello and GitHub webhook listener (hosted mode) |
| `orchestration/health.py` | heartbeat served by `/healthz` |
| `orchestration/scheduler.py` | queue watcher (polls Queued), budgets, recovery, report server |
| `eval/` (repo root) and `eval/` (in `src/lights_out/`) | sample repository, evaluation tasks and the `lights-out eval` runner |
| `reporting/store.py` | SQLite run log and per-run stage timeline |
| `reporting/report.py` / `templates/dashboard.html` | dashboard data (`data.json`) and the self-contained dashboard page |

## Pull requests

- One topic per pull request, with tests for new behaviour.
- Add a line under `Unreleased` in [CHANGELOG.md](CHANGELOG.md), and update `docs/` when a setting or behaviour
  changes. Every setting must be listed in [docs/configuration.md](docs/configuration.md); a test checks it.
- Don't include tokens, board ids or agent transcripts in issues, tests or logs.

By contributing you agree that your work is released under the [MIT license](LICENSE).
