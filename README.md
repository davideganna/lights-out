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

You need Docker Compose 2.24 or newer, a Trello board (or a Jira Cloud project, see [Using Jira](#using-jira)), a GitHub token, and a Claude credential
(`ANTHROPIC_API_KEY` or `CLAUDE_CODE_OAUTH_TOKEN`).

1. `docker compose build`
2. `docker compose run --rm -it -v "$PWD:/out" lights-out init --out /out` walks you through the setup (details
   under [Setup](#setup)).
3. In `docker-compose.yml`, uncomment the `./lights-out.yaml:/app/lights-out.yaml:ro` line.
4. `docker compose run --rm lights-out doctor`
5. `docker compose up -d`
6. Write a card in **To Do** with a repository label, move it to **Queued**, and watch the dashboard at
   <http://localhost:8080/>.

To process what is queued right now and exit instead of running the daemon:
`docker compose run --rm lights-out run-once`.

## How it works

Write cards in *To Do*; **the moment you move one to *Queued***, lights-out picks it up (it checks the column
every `POLL_SECONDS`, default 15) and Claude agents carry it through to a merged pull request. Cards are handled
one at a time, top first. For each card:

1. **Triage** (Opus, read-only): is this clear, PR-sized work? Any kind of ticket is fine:
   features, bug fixes, refactors, setup, tests, docs. If it's unclear or too big, the agent
   comments its questions on the card and moves it to **Needs Info**.
2. **Implement** (Sonnet): writes the code and tests in a fresh clone on branch `agent/<id>-<slug>`.
3. **Check**: the orchestrator runs `make check` itself. If it fails, the output goes back to the
   coder (up to `MAX_FIX_ATTEMPTS` times, default 3).
4. **Review** (Opus, read-only, separate context): approves, or sends issues back to the coder
   (up to `MAX_REVIEW_ROUNDS` times, default 2).
5. **Deliver**: pushes the branch, opens a PR, waits for GitHub Actions, **squash-merges when CI
   is green**, comments the PR link on the card and moves it to **Done**. If CI fails, the logs go back
   to the coder, which fixes and pushes again, up to `MAX_CI_FIX_ATTEMPTS` times (default 2, `0` disables).

Whatever happens, the card gets a comment.

### Card lifecycle

```
To Do ─► Queued ─► Triaged ─► In Progress ─► Verifying ─► Reviewing ─► PR Opened ─► Done
(you)    (you)      triage      implement      make check    review       PR open,     merged
                                                                          waiting CI
              side columns:  Needs Info   Failed
```

- **To Do** is your own backlog column, not a configured list. **Queued** (`ready`) is the one you move cards
  into to start work. The other column names are the `lists:` settings (see [Configuration file](#configuration-file)).
- **Needs Info**: the ticket is unclear or too big, it has no or several repository labels (see
  [Choosing the repository](#choosing-the-repository)), or the member who queued it is not in `ALLOWED_MEMBERS`.
  The card gets a comment; answer it and move the card back to Queued.
- **Failed**: checks or review that never pass, and other errors, with a comment. If a CI failure, a CI timeout or
  a repository without CI (and `MERGE_WITHOUT_CI` off) stops delivery, the PR is left open and the card goes to
  Failed too. Setting the `failed` list to `""` sends these cards to Needs Info instead. A PR closed without merge
  also moves its card to Failed.
- **PR Opened**: the PR is open and waiting for CI, or CI is green but a human must approve it (risky or large
  change, see [Safety model](#safety-model) and [Merging held PRs](#merging-held-prs)).
- Cards left mid-flight by a restart go back to Queued (see Crash recovery in the Safety model).

Why polling instead of a Trello webhook: webhooks must call a public HTTPS URL, and the agent runs
on your machine. Polling one column every 15 s is cheap and exposes nothing. If you host it publicly
later, a webhook can replace the poll; see [Webhooks (hosted mode)](#webhooks-hosted-mode).

## Setup

The Quickstart uses `init`, which asks for your Trello key and token and picks the board, asks for a GitHub
token and the repositories (with a Trello label each), asks for the Claude credential, and checks each one right
away. It then writes `.env` (mode 600, the secrets) and `lights-out.yaml` (everything else), and offers to create
the board columns and labels and to bootstrap empty repositories. It refuses to overwrite existing files unless you
pass `--force`, and Ctrl-C before the end writes nothing. From then on, moving a card to **Queued** starts the
agent.

### Manual setup

Instead of `init`, do it by hand:

1. Credentials: copy `.env.example` to `.env` and fill it in. Other settings can go in `.env` or in
   [`lights-out.yaml`](#configuration-file).
   - `ANTHROPIC_API_KEY`, or `CLAUDE_CODE_OAUTH_TOKEN` from `claude setup-token`.
   - Trello: get the API key at <https://trello.com/power-ups/admin> (create a Power-Up, then
     "API key"), then generate a token from the link on that page.
   - `REPO_LABELS`: which repositories lights-out may work on, keyed by Trello label, e.g.
     `REPO_LABELS=web=acme/website,api=acme/api`. See [Choosing the repository](#choosing-the-repository).
   - `ALLOWED_MEMBERS`: Trello usernames (without `@`) allowed to queue cards, e.g. `ALLOWED_MEMBERS=alice,bob`.
     Strongly recommended; see the Safety model.
   - Optional: `HUMAN_REVIEW_PATHS` and `MAX_AUTO_MERGE_LINES` decide which changes need a human to merge;
     see the Safety model.
   - Optional: `PLANNER_MODEL`, `CODER_MODEL`, `REVIEWER_MODEL` pick the model per role, and `PLANNER_EFFORT`
     (default `high`), `CODER_EFFORT` (default empty) and `REVIEWER_EFFORT` (default `high`) pick the effort
     (`low`, `medium`, `high`, `xhigh`, `max`). Empty means the model's default effort. Any other value is a
     config error. Each run records the models and efforts used as `settings` in the run log and `data.json`.
   - Optional: `HEALTH_STALE_S` (default 900): seconds without a sign of life before `/healthz` reports
     stale; see [Monitoring](#monitoring).
   - GitHub: a fine-grained token limited to those repositories with *Contents*, *Pull requests* and
     *Workflows* set to read/write and *Checks* set to read. Optionally add *Actions* set to read so CI
     failure logs can be sent to the coder (without it only check summaries are available), and
     *Administration* set to read so `doctor` can verify branch protection (without it, `doctor` only warns).
   - Or, instead of a personal token, a GitHub App: see [Using a GitHub App](#using-a-github-app).
   - `TRELLO_BOARD_ID`: the board whose *Queued* column drives the work.
   - `TRACKER`: the issue tracker (optional): `trello` (default) or `jira`; see [Using Jira](#using-jira).
2. Get the image and check: `docker compose pull && docker compose run --rm lights-out doctor`
   - `docker compose pull` uses the published image `ghcr.io/davideganna/lights-out:latest` (no local build).
   - `docker compose build` builds from your checkout instead, for local changes or unreleased code.
   - To pin a release, change the `:latest` tag in `docker-compose.yml` to a version such as `:0.2.0`.
   `doctor` also checks the Claude credentials with a tiny real request, well under one cent.
   If you set `ALERT_WEBHOOK_URL`, send a test message with `docker compose run --rm lights-out test-alert`.
3. Create any missing board columns and repository labels: `docker compose run --rm lights-out setup-board`
4. If a repository is empty, give it a first commit (CI workflow running `make check`, a Makefile
   and a `CLAUDE.md` with conventions): `docker compose run --rm lights-out bootstrap <label>`
5. Start it: `docker compose up -d` (or `run-once`, as in the Quickstart).


## Usage

### Choosing the repository

The board decides which repository each card is about, through labels. `REPO_LABELS` maps a label
to a repository:

```
REPO_LABELS=web=acme/website,api=acme/api
```

A card labelled **web** is implemented in `acme/website`. Other labels (bug, urgent, …) are ignored.
A card with no repository label, or with two, goes to **Needs Info** with a comment listing the valid
labels, unless `DEFAULT_REPO` is set, in which case unlabelled cards go there. Only repositories
listed in `REPO_LABELS` or `DEFAULT_REPO` can ever be touched, and the GitHub token must cover all of
them (`doctor` checks this).

### Writing good cards

- One piece of work per card, small enough for one PR, with exactly one repository label.
- Describe the expected behaviour; put acceptance criteria in a checklist.
- If the agent asks questions, answer them in a comment and move the card back to Queued. It reads
  the whole comment thread.

### Dashboard

A live **dashboard** at <http://localhost:8080/> (`REPORT_PORT`) shows what the agent is doing and how well it's
doing it: runs per day by outcome, merge rate, spend and cost per merged card, time and cost per stage, where
unmerged runs stopped, cost vs. duration, per-repository numbers, and every run with its stage timeline. Filter by
time range, repository, outcome or text; every chart has a table view. It refreshes every 15 seconds and needs no
internet access.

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

## Branch protection

lights-out merges automatically once CI is green. If the base branch (`BASE_BRANCH`, default `main`) of a
target repository is not protected, nothing stops a direct push or a merge without CI. Set this up on every
target repository (Settings → Branches → add a branch protection rule, or Settings → Rules → Rulesets):

1. Require a pull request before merging.
2. Require status checks to pass before merging, and select the CI jobs. For lights-out itself these are
   `check` and `docker` (from `.github/workflows/ci.yml`).
3. Block force pushes.
4. Don't allow bypassing: tick "Do not allow bypassing the above settings" (or "Include administrators");
   for a ruleset, leave the bypass list empty.

`lights-out doctor` reads both classic protection and active rulesets for the base branch (each repository's own
`base_branch` if it overrides it, else `BASE_BRANCH`) of every repository
in `REPO_LABELS` and `DEFAULT_REPO`:

- Problems (exit 1): no protection, no required status checks, or force pushes allowed.
- Warnings (exit 0): admins not included in classic protection, rulesets (their bypass actors can't be read
  with a normal token, so check them by hand), and a 403 because the token lacks *Administration: read*.

## Webhooks (hosted mode)

By default lights-out polls the board every `POLL_SECONDS`. In hosted mode Trello can tell it about
changes right away. Polling stays as the fallback, so raise `POLL_SECONDS` (e.g. to `300`).

- `WEBHOOK_PORT`: port of a separate listener (`0` or empty = off, the default). It serves **only** `/webhooks/...` (404 for
  everything else), so the dashboard stays on localhost. Publish the port in `docker-compose.yml`
  (see the commented example) and put a TLS reverse proxy in front; lights-out does not do TLS.
- `PUBLIC_URL`: the externally reachable base URL, e.g. `https://lights-out.example.com` (required).
- `TRELLO_API_SECRET`: the secret at <https://trello.com/app-key> (required). Calls are verified with
  the `X-Trello-Webhook` HMAC signature; bad signatures get 401.
- `lights-out webhooks register` creates (or updates) the board's webhook for `PUBLIC_URL/webhooks/trello`;
  `webhooks list` shows the token's webhooks; `webhooks delete` removes this one.
- `lights-out doctor` checks the settings and that the webhook exists and is active.

Deploying on a VPS: see [deploy/README.md](deploy/README.md).

A card moved into or created in the ready list, or a comment on a card in Needs Info, wakes the watcher.
Trello only for now; Jira webhooks are not supported.

### GitHub webhooks

GitHub can also wake lights-out right away: PR comments, reviews and closes run the PR watcher without
waiting for `PR_POLL_SECONDS`, and a finished check suite ends the CI wait early. The watcher still runs
only when no card is in progress.

- `GITHUB_WEBHOOK_SECRET`: a secret of your choice (optional). Without it `/webhooks/github` answers 404.
  It needs `WEBHOOK_PORT` and `PUBLIC_URL` as above. Calls are verified with `X-Hub-Signature-256`; bad
  signatures get 401.
- In the repository: Settings → Webhooks → Add webhook. Payload URL `PUBLIC_URL/webhooks/github`, content
  type `application/json`, the same secret, and "Let me select individual events": Issue comments, Pull
  requests, Pull request reviews, Pull request review comments and Check suites.
- Repositories not in `REPO_LABELS`/`DEFAULT_REPO` are ignored. Polling (`PR_POLL_SECONDS`, the CI poll)
  stays as the fallback.
- With a GitHub App, its own webhook (App settings: webhook URL plus the same secret) can be used
  instead, subscribed to the same events.

## Monitoring

The dashboard server answers `GET /healthz` with JSON:

```json
{"status": "ok", "last_beat": "2026-01-01T12:00:00+00:00", "age_s": 12, "current_card": "20", "stage": "ci"}
```

It returns HTTP 200 while the last sign of life is at most `HEALTH_STALE_S` seconds old (default 900) and
HTTP 503 with `"status": "stale"` otherwise. `current_card` and `stage` are `null` when idle.

What counts as a beat: each poll of the Queued list, each stage change, each poll while waiting for CI, and
every 60 seconds while a card is being processed (so long agent calls stay alive).

- `docker ps` shows `healthy`/`unhealthy` (the image has a `HEALTHCHECK` that calls `/healthz`), and
  `docker inspect --format '{{.State.Health.Status}}' <container>` prints it. Compose's
  `restart: unless-stopped` does not restart an unhealthy container; it only restarts one that exited.
- An external uptime monitor must run on the same host (`http://127.0.0.1:8080/healthz`) or reach it through
  a reverse proxy, because the dashboard port is published on localhost only.
- Limitation: blocking stages (`make check`, up to `CHECK_TIMEOUT_S`, default 1200) do not beat. If your
  checks run long, set `HEALTH_STALE_S` above `CHECK_TIMEOUT_S`.
- Only the `run` command serves `/healthz`, so one-off `docker compose run` containers show as unhealthy.

## Alerts

Set `ALERT_WEBHOOK_URL` to be told when something needs you. lights-out sends `POST <url>` with the JSON
body `{"text": "lights-out: ..."}` (Slack's incoming-webhook format). Examples:

- Slack: `https://hooks.slack.com/services/...`
- Discord: `https://discord.com/api/webhooks/<id>/<token>/slack` (note the `/slack` suffix)
- Mattermost: `https://<host>/hooks/<id>`

Every message starts with `lights-out:` and names the card (number, title, URL) and the PR when there is one.
`ALERT_EVENTS` picks a comma-separated subset of the events (default: all; unknown names are a config error):

- `failed`: a card failed, with the stage and the first line of the error
- `pr_open`: a PR was opened but not merged (CI failed, CI timeout, no CI, needs human approval)
- `needs_info`: a card was sent to Needs Info
- `budget`: the daily budget (`MAX_DAY_USD`) is used up (once per day)
- `lifecycle`: the service started or is stopping (`run` daemon only)
- `error`: an unexpected exception in the scheduler loop

`lights-out test-alert` sends one test message (ignoring `ALERT_EVENTS`) and says whether it worked;
`doctor` only reports whether alerts are on. The URL is a secret: it is never logged or printed, and the
coding agent never sees it. A failed alert is logged as a warning and never fails a card.

## Evaluation

`lights-out eval` runs the real pipeline (real Claude agents, real `make check`, real review) on the sample tickets in
`eval/tasks/` against a small sample repository (`eval/sample-repo/`), without Trello or GitHub. Afterwards it
checks the merged result with acceptance tests the agents never saw. **It costs real money**: every task makes real
Claude calls, and `--max-usd` (default 30) stops the run before a task starts once that much has been spent.

```
docker compose run --rm -v "$PWD/eval-results:/app/eval-results" lights-out eval [--tasks id1,id2] [--repeat N] [--out DIR] [--max-usd X]
```

Results go to `DIR/results.json` (default `eval-results/<UTC timestamp>/`), with a line per task on stdout. The eval
database, workspaces and agent transcripts also live in `DIR`, never in `/data`. The exit code is 0 whenever the
evaluation completes, whatever the pass rate. A task is a directory with `task.toml`, hidden `acceptance/` tests, an
optional `setup.patch` and an optional `solution.patch` (a reference solution used only by the repository's own
tests and never shown to agents); see the existing ones.

`lights-out eval` also prints a metrics summary and writes `report.md` next to `results.json`. To report on results
(or compare with a baseline; exit code 1 on a regression of more than 10 points in success or false proceed rate):

```
lights-out eval-report RESULTS [RESULTS ...] [--baseline BASELINE] [--markdown OUT.md]
```

### In CI

Published results: [`eval/RESULTS.md`](eval/RESULTS.md).

- **Manually:** Actions → Eval → Run workflow, with the inputs `tasks`, `repeat` and `max_usd`.
- **`run-eval` label:** on same-repository PRs that change `src/lights_out/agents/` or `src/lights_out/core/config.py`,
  the eval runs when the label is added and on each new push while it stays on. It never runs on forks. It posts or
  updates one PR comment with the report and fails on a regression against `eval/baseline.json`.
- **Repository secret:** add `CLAUDE_CODE_OAUTH_TOKEN` (or `ANTHROPIC_API_KEY` as a fallback).
- **Cost:** a full run costs real money (roughly a dollar or more per task), so it never runs on every push.

## Development

`make check` runs ruff and the test suite (it creates a local `.venv`). Without a local Python:
`docker build -f docker/Dockerfile.test -t lights-out-test . && docker run --rm lights-out-test`.
CI runs `make check` and builds the Docker image on every push and pull request.

Releases are described in [RELEASING.md](RELEASING.md): pushing a tag `vX.Y.Z` triggers
`.github/workflows/release.yml`, which publishes the image and a GitHub Release.

See [ROADMAP.md](ROADMAP.md) for what's next and [CHANGELOG.md](CHANGELOG.md) for what changed.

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

## License

[MIT](LICENSE)
