# lights-out

**Turn Trello cards (or Jira Cloud issues) into reviewed, CI-green, squash-merged pull requests on your
GitHub repository, using Claude agents.** lights-out is a self-hosted orchestrator for small teams and solo
developers who want to hand off PR-sized tickets: write a card, move it to *Queued*, and get a merged PR with a
comment on the card. It polls your board, so it needs no public URL, and it ships a local dashboard
(<http://localhost:8080/>) showing what the agent is doing and how well.

> **Status: beta.** Start with a repository you can afford to experiment on, protect its `main` branch
> ([how](docs/security.md#branch-protection)) and keep the budgets low. No evaluation results are published yet.

## Quickstart

You need Docker Compose 2.24 or newer, a Trello board (or a Jira Cloud project, see
[Using Jira](docs/configuration.md#using-jira)), a GitHub token, and a Claude credential
(`ANTHROPIC_API_KEY` or `CLAUDE_CODE_OAUTH_TOKEN`). The commands work in bash, zsh and PowerShell.

1. `git clone https://github.com/davideganna/lights-out.git`, then `cd lights-out` and `docker compose pull`
2. `docker compose run --rm -it -v "${PWD}:/out" lights-out init --out /out` walks you through the setup and
   writes `.env` (secrets) and `lights-out.yaml` (everything else).
3. In `docker-compose.yml`, uncomment the `./lights-out.yaml:/app/lights-out.yaml:ro` line.
4. `docker compose run --rm lights-out doctor`
5. `docker compose up -d`
6. Write a card in **To Do** with a repository label, move it to **Queued**, and watch the dashboard at
   <http://localhost:8080/>.

To process what is queued right now and exit instead of running the daemon:
`docker compose run --rm lights-out run-once`.

## How it works

Move a card to **Queued** and Claude agents carry it through, one card at a time, top first:

1. **Triage** (read-only): is this clear, PR-sized work? If not, the card goes to **Needs Info** with questions.
2. **Implement**: code and tests in a fresh clone on branch `agent/<id>-<slug>`.
3. **Check**: the orchestrator runs `make check` itself and sends failures back to the coder.
4. **Review**: a separate read-only agent approves or sends issues back.
5. **Deliver**: pushes the branch, opens a PR, waits for CI and squash-merges when it is green. The card gets a
   comment and moves to **Done**.

> **Security:** the dashboard links the agents' full transcripts (code and prompts) and has no login.
> `docker-compose.yml` publishes it on `127.0.0.1` only. Don't expose it publicly; to view it remotely use an
> SSH tunnel (`ssh -L 8080:localhost:8080 host`) or similar.

## Documentation

Full documentation: <https://davideganna.github.io/lights-out/>. Sources are in [`docs/`](docs/); to preview
them locally run `pip install ".[docs]" && mkdocs serve` (or `mkdocs build --strict` to build them).

- [Quick start](docs/quick-start.md), including manual setup and all commands
- [How it works](docs/how-it-works.md): stages, card lifecycle, budgets, merge policy
- [Configuration reference](docs/configuration.md): every setting, Jira, GitHub App, webhooks, `lights-out.yaml`
- [Security model](docs/security.md) and branch protection
- [Writing good cards](docs/writing-cards.md)
- [Monitoring](docs/monitoring.md), [Evaluation](docs/evaluation.md), [Troubleshooting](docs/troubleshooting.md)
- Deploying on a small VPS: [deploy/README.md](deploy/README.md)

## Contributing and security reports

See [CONTRIBUTING.md](CONTRIBUTING.md). Report vulnerabilities privately, as described in [SECURITY.md](SECURITY.md).

## Layout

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

## Development

`make check` runs ruff and the test suite (it creates a local `.venv`). Without a local Python:
`docker build -f docker/Dockerfile.test -t lights-out-test . && docker run --rm lights-out-test`.
CI runs `make check` and builds the Docker image on every push and pull request.

Releases are described in [RELEASING.md](RELEASING.md): pushing a tag `vX.Y.Z` triggers
`.github/workflows/release.yml`, which publishes the image and a GitHub Release.

See [ROADMAP.md](ROADMAP.md) for what's next and [CHANGELOG.md](CHANGELOG.md) for what changed.

## License

[MIT](LICENSE)
