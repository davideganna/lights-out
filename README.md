# lights-out

**Turn Trello cards (or Jira Cloud issues) into reviewed, CI-green, squash-merged pull requests on your
GitHub repository, using Claude agents.** lights-out is a self-hosted orchestrator for small teams and solo
developers who want to hand off PR-sized tickets: write a card, move it to *Queued*, and get a merged PR with a
comment on the card. It polls your board, so it needs no public URL, and it ships a local dashboard
(<http://localhost:8080/>) showing what the agent is doing and how well.

## Contents

- [Quickstart](#quickstart)
- [How it works](#how-it-works)
  - [Card lifecycle](#card-lifecycle)
- [Setup](#setup)
  - [Manual setup](#manual-setup)
- [Usage](#usage)
  - [Choosing the repository](#choosing-the-repository)
  - [Writing good cards](#writing-good-cards)
  - [Dashboard](#dashboard)
  - [Commands](#commands)
  - [Merging held PRs](#merging-held-prs)
  - [Asking for changes on a lights-out PR](#asking-for-changes-on-a-lights-out-pr)
- [Safety model](#safety-model)
  - [Egress allow-list](#egress-allow-list)
- [Configuration file](#configuration-file)
- [Using Jira](#using-jira)
- [Using a GitHub App](#using-a-github-app)
- [Branch protection](#branch-protection)
- [Webhooks (hosted mode)](#webhooks-hosted-mode)
  - [GitHub webhooks](#github-webhooks)
- [Monitoring](#monitoring)
- [Alerts](#alerts)
- [Evaluation](#evaluation)
  - [In CI](#in-ci)
- [Development](#development)
- [Layout](#layout)
- [License](#license)

## Quickstart

You need Docker Compose 2.24 or newer, a Trello board (or a Jira Cloud project, see
[Using Jira](docs/configuration.md#using-jira)), a GitHub token, and a Claude credential
(`ANTHROPIC_API_KEY` or `CLAUDE_CODE_OAUTH_TOKEN`).

1. `docker compose build`
2. `docker compose run --rm -it -v "$PWD:/out" lights-out init --out /out` walks you through the setup and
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

### Commands

Run them with `docker compose run --rm lights-out <command>`.

| Command | What it does |
|---|---|
| `run` | daemon: process cards as soon as they are queued, serve the dashboard (what `docker compose up -d` starts) |
| `run-once` | process every Queued card now, then exit |
| `init [--out DIR] [--force]` | interactive setup: check credentials, write `.env` and `lights-out.yaml` |
| `doctor` | check the tracker, GitHub (including branch protection) and Claude |
| `config` | print the effective settings and where each value comes from; needs no credentials |
| `setup-board` | create missing board columns and repository labels (Jira: list missing statuses) |
| `bootstrap <label>` | give an empty repository its first commit (CI, Makefile, `CLAUDE.md`); label or `owner/repo` |
| `test-alert` | send a test message to `ALERT_WEBHOOK_URL` |
| `webhooks register\|list\|delete` | manage the Trello webhook (see [Webhooks](#webhooks-hosted-mode)) |
| `report` | regenerate today's HTML report |
| `eval`, `eval-report` | evaluation, see [Evaluation](#evaluation) |
| `--version` | print the version |

### Merging held PRs

A PR held for human approval (or left open after a CI problem) is followed up by lights-out. GitHub doesn't let
an author approve their own PR and lights-out opens PRs with the owner's personal token (with a [GitHub App](#using-a-github-app) the bot is the
author, so a review works too), approval can be a comment:

- Comment exactly `/lights-out merge` (surrounding whitespace is ignored) on the PR. It counts only if it was
  posted after the PR's latest commit by a user with write, maintain or admin access to the repository.
  Comments starting with lights-out's own marker never count.
- An approving review from another user with write access (not the PR author) on the latest commit counts too.
- CI on the latest commit must be green; otherwise lights-out replies on the PR with the reason and does not
  merge. Post the command again once CI is green: each command is acted on only once.
- On success the PR is squash-merged, the branch deleted and the card moved to Done. This overrides the
  merge policy hold, since a human approved.
- PRs merged by hand are synced (card to Done, run `merged`); PRs closed without merging move the card to Failed and send a
  `pr_open` alert. A card is moved only if it is still in PR Opened (the run is updated either way), and the `agent/*` branch is deleted after a human merge.

The watcher runs only when no card is in progress, at most every `PR_POLL_SECONDS` (default 120), and once at startup. `PR_POLL_SECONDS=0` disables it.

### Asking for changes on a lights-out PR

To get a change on a PR lights-out opened, just say so on GitHub:

- comment on the PR, leave comments on specific lines of the diff, or submit a review with comments or
  changes requested (review bodies count; approvals alone don't).
- Only feedback from users with write, maintain or admin access counts, posted after the PR's latest commit.
  lights-out's own messages and the `/lights-out merge` command are never feedback; the command is checked
  first, so a PR with an approval is merged rather than revised.

lights-out then starts a revision run (it shows on the dashboard): the card moves to In Progress, a fresh coder
session gets the ticket, the current diff and the feedback, and checks, review and delivery run as for a new
card. A PR that is held for human approval stays held if the merge policy still requires it. When done,
lights-out replies on the PR with a summary and the comments it addressed. Each comment triggers a revision
only once. If a revision fails, the PR is left as it was and the error is posted on the PR and the card.

`MAX_PR_REVISIONS` (default 3) limits revisions per PR; after that lights-out says on the PR that a human needs to
take over and stops revising it. Revisions count towards `MAX_DAY_USD` and the 3 attempts per card per day;
feedback that arrives when either limit is reached is picked up once it clears.


## Safety model

- **Secrets stay with the orchestrator.** It runs as root in the container and is the only process
  holding the GitHub and Trello tokens; it removes them from its environment at startup. Claude
  Code, and every command it runs, plus `make check`, run as the unprivileged `agent` user
  (`docker/claude-as-agent`), which can't read root's environment or files.
- **It only pushes to `agent/*` branches** and changes `main` only through a squash-merged PR.
- **It merges only after CI passes.** If the repository has no CI, it leaves the PR open unless
  `MERGE_WITHOUT_CI=true`.
- **It expects the base branch to be protected.** See [Branch protection](#branch-protection); `doctor` checks it.
- **Risky or large changes are left for a human.** Even with green CI, the PR is not merged (the card stays
  in PR Opened, with a comment listing why) if it touches a path matching `HUMAN_REVIEW_PATHS` (CI,
  dependencies, auth, migrations; comma-separated globs, see `.env.example` for the default list) or changes
  more than `MAX_AUTO_MERGE_LINES` lines (added + deleted, default `400`). Set `HUMAN_REVIEW_PATHS=` (empty)
  to disable path holds and `MAX_AUTO_MERGE_LINES=0` to disable the size limit.
- **Only allowed members can queue work.** With `ALLOWED_MEMBERS` set (Trello usernames, comma-separated),
  a card is processed only if the member who moved it into **Queued** is on the list; otherwise it goes to
  Needs Info without any agent call. Comments by other members are left out of what the agents read
  (lights-out's own comments are kept). If it is empty, any board member can queue work; `run` and
  `doctor` warn about it.
- **Budgets:** `MAX_TICKET_USD` per card (default `10`, enforced across all agent calls) and `MAX_DAY_USD`
  per day (default `50`). A card re-queued after failing is retried at most 3 times a day.
- **Crash recovery:** cards left mid-flight by a restart go back to Queued with a comment.
  A normal stop (SIGTERM, Ctrl-C, `docker compose stop`) stops taking new cards and puts the
  current card back right away if it is in an agent stage. Blocking stages (checks, and delivery: push,
  PR, CI wait, merge) run to the end instead; if that takes longer than the 30 s `stop_grace_period`
  (e.g. waiting for CI), Docker kills the process and the crash recovery above applies.

### Egress allow-list

By default the container can reach the whole internet. The optional overlay `docker-compose.egress.yml` moves it to
a network without internet access, where a small proxy (`egress`) is the only way out:

```bash
docker compose -f docker-compose.yml -f docker-compose.egress.yml up -d --build
```

- Allowed: Claude, GitHub, Trello, PyPI and npm, HTTPS only (`DEFAULT_ALLOW` in `integrations/egress.py`).
- Add hosts with `EGRESS_ALLOW` in `.env` (comma-separated, `example.com` or `*.example.com`). You need this for a
  Jira site, the host of `ALERT_WEBHOOK_URL` and any other package registry.
- `docker compose logs egress` lists refused hosts. Run `doctor` with the same two `-f` options to check the setup.
- It limits where code can connect, not what it sends: an agent could still post data to an allowed host such as
  GitHub with credentials of its own.
- On a Linux host, services listening on all of the host's interfaces can still be reached from the container.

## Configuration file

Besides `.env`, lights-out reads an optional YAML file, `lights-out.yaml` in the working directory
(`/app` in the Docker image). Set `LIGHTS_OUT_CONFIG` to use another path. A missing file at the default
path is fine; a missing file at an explicit `LIGHTS_OUT_CONFIG` is a config error. Copy
`lights-out.example.yaml`, which lists every setting with its default (the defaults quoted in this README match it).

- Keys are the setting names in lower case: `max_day_usd`, `check_command`, `base_branch`, …
- `lists:` maps the stages to Trello list names (`ready: Queued`; the `LIST_*` variables).
- `repos:` maps labels to repositories (`lights-out: davideganna/lights-out`; `REPO_LABELS`).
- A `repos:` entry is either a plain `owner/repo` or a mapping with `repo:` plus per-repository overrides:

  ```yaml
  repos:
    lights-out: davideganna/lights-out
    web:
      repo: acme/web
      base_branch: develop
      check_command: npm run check
      human_review_paths: ["migrations/**", ".github/**"]
      max_auto_merge_lines: 200
      merge_without_ci: false
  ```

  Only `base_branch`, `check_command`, `check_timeout_s`, `ci_timeout_s`, `human_review_paths`,
  `max_auto_merge_lines`, `max_ticket_usd` and `merge_without_ci` can be overridden; any other key is a config
  error. Two entries for the same repository can't both have overrides. If `REPO_LABELS` is set in the
  environment, it wins: its repositories have no overrides, and `lights-out config` warns that the file's are
  ignored. `lights-out config` shows the overrides as `repos.<label>.<key>` lines.
- `allowed_members`, `human_review_paths` and `alert_events` are YAML lists.
- **Precedence:** an environment variable, if set (even empty), wins over the file, and the file wins over
  the built-in default. Existing `.env`-only setups keep working unchanged.
- **Secrets never go in the file:** `GITHUB_TOKEN`, `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY_FILE`, `TRELLO_API_KEY`, `TRELLO_TOKEN`, `JIRA_API_TOKEN`, `TRELLO_API_SECRET`, `GITHUB_WEBHOOK_SECRET`, `ALERT_WEBHOOK_URL`,
  `CLAUDE_CODE_OAUTH_TOKEN` and `ANTHROPIC_API_KEY` in the file are a config error; keep them in `.env`.
- Unknown keys (the error lists the valid ones) and wrong types (the error names the key) are config
  errors. Strings are strict: quote numbers that should be text.
- With Docker Compose, uncomment the `./lights-out.yaml:/app/lights-out.yaml:ro` mount in
  `docker-compose.yml` (Compose can't make a mount optional). In the image `DATA_DIR` and `AGENT_USER`
  are set by the Dockerfile, so the environment overrides those keys. The Dockerfile `HEALTHCHECK` reads
  `REPORT_PORT` from the environment only.
- `lights-out config` prints the effective settings, one per line, with the source (`env`, `file` or
  `default`). Secrets show only as `set` or `not set`. It needs no credentials.

## Using Jira

lights-out can use a Jira **Cloud** project instead of a Trello board (REST API v3; Jira Server and
Data Center are not supported). One Jira project per instance: the stage "columns" are Jira **status
names**, and `lists:` / the `LIST_*` settings map the stages to them (for example `ready: Queued`).
Repository routing uses Jira labels exactly like Trello labels (`REPO_LABELS`).

| Setting | Meaning |
|---|---|
| `TRACKER=jira` | use Jira; the `TRELLO_*` settings are then not needed |
| `JIRA_BASE_URL` | e.g. `https://acme.atlassian.net` (must be https) |
| `JIRA_EMAIL` | email of the Atlassian account lights-out acts as |
| `JIRA_API_TOKEN` | API token of that account, from <https://id.atlassian.com/manage-profile/security/api-tokens> (secret, `.env` only) |
| `JIRA_PROJECT_KEY` | e.g. `LO` |
| `JIRA_JQL` | optional extra JQL, ANDed to every search (e.g. `issuetype = Task`) |

Issues are searched with `project = KEY AND status = "<status>" [AND (JIRA_JQL)] ORDER BY Rank ASC`,
so the top issue of the ready status is handled first. Branches use the lower-cased key
(`agent/lo-12-add-filter`).

**Suggested workflow.** Statuses: Queued → Triaged → In Progress → Verifying → Reviewing → PR Opened →
Done, plus Needs Info and Failed. Allow transitions from any status ("All" transitions) because the
pipeline moves issues backwards and sideways. `lights-out setup-board` checks that the project's
workflow has every configured status and lists the missing ones, but it **cannot create statuses**:
add them in Jira (Project settings → Workflows). `lights-out doctor` shows the authenticated
account, the statuses found or missing, and the transitions reachable from an issue in the ready status.

**Permissions** the account needs in the project: Browse projects, Edit issues, Transition issues and
Add comments.

**`ALLOWED_MEMBERS`** is compared with the account's email address when Jira returns it (it depends on
the user's profile visibility settings), otherwise with the account id. To find an account id, open the
user's profile in Jira: it is the last part of the URL (`/jira/people/<account id>`), or call
`GET /rest/api/3/myself` with the token.

## Using a GitHub App

Instead of a personal token, lights-out can act as a GitHub App: it gets its own identity (`<app-slug>[bot]`),
permissions scoped per repository and short-lived tokens, and it isn't tied to a person.

1. Create the App: GitHub → Settings → Developer settings → GitHub Apps → New GitHub App. No webhook is needed
   (untick "Active").
2. Repository permissions: Contents read/write, Pull requests read/write, Checks read, Actions read, Commit
   statuses read, Administration read (for the branch-protection check in `doctor`), Metadata read, and
   Workflows read/write (without it `bootstrap` and any change under `.github/workflows` can't be pushed).
3. Generate a private key and download the `.pem`. On the host run `chown root:root github-app.pem` and
   `chmod 600 github-app.pem` so the agent user can't read it.
4. Mount it read-only (see the commented line in `docker-compose.yml`) and set, without `GITHUB_TOKEN`:
   `GITHUB_APP_ID=<id>` and `GITHUB_APP_PRIVATE_KEY_FILE=/run/secrets/github-app.pem`. Setting only one of the two,
   or the App together with `GITHUB_TOKEN`, is a config error.
5. Install the App on every repository in `REPO_LABELS`/`DEFAULT_REPO`, then run `lights-out doctor`. It shows
   the App's slug, whether it is installed on each repository, and the usual push and branch-protection checks.

Commits are authored as `<slug>[bot]` unless `GIT_AUTHOR_NAME`/`GIT_AUTHOR_EMAIL` are set. Because the bot is
the PR author, a human's approving review on the PR also merges it via the PR watcher (see
[Merging held PRs](#merging-held-prs)).

Full documentation: <https://davideganna.github.io/lights-out/>. Sources are in [`docs/`](docs/); to preview
them locally run `pip install ".[docs]" && mkdocs serve` (or `mkdocs build --strict` to build them).

- [Quick start](docs/quick-start.md), including manual setup and all commands
- [How it works](docs/how-it-works.md): stages, card lifecycle, budgets, merge policy
- [Configuration reference](docs/configuration.md): every setting, Jira, GitHub App, webhooks, `lights-out.yaml`
- [Security model](docs/security.md) and branch protection
- [Writing good cards](docs/writing-cards.md)
- [Monitoring](docs/monitoring.md), [Evaluation](docs/evaluation.md), [Troubleshooting](docs/troubleshooting.md)
- Deploying on a small VPS: [deploy/README.md](deploy/README.md)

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
