# Configuration reference

Every setting is an environment variable (put it in `.env`). All non-secret settings can also go in the
optional [configuration file](#configuration-file), `lights-out.yaml`, where the key is the lower-case name.
Secrets (the last column) belong in `.env` only. `lights-out config` prints the effective values and where
each comes from. Templates:
[`.env.example`](https://github.com/davideganna/lights-out/blob/main/.env.example) and
[`lights-out.example.yaml`](https://github.com/davideganna/lights-out/blob/main/lights-out.example.yaml).

## Tracker

| Name | Default | Description | Secret |
|---|---|---|---|
| `TRACKER` | `trello` | Issue tracker: `trello` or `jira`. | no |
| `TRELLO_API_KEY` | none | Trello API key, from <https://trello.com/power-ups/admin>. Required for Trello. | yes |
| `TRELLO_TOKEN` | none | Trello token generated from the API key page. Required for Trello. | yes |
| `TRELLO_BOARD_ID` | none | The board whose Queued column drives the work. Required for Trello. | no |
| `JIRA_BASE_URL` | none | For example `https://acme.atlassian.net` (must be https). | no |
| `JIRA_EMAIL` | none | Email of the Atlassian account lights-out acts as. | no |
| `JIRA_API_TOKEN` | none | API token of that account, from <https://id.atlassian.com/manage-profile/security/api-tokens>. | yes |
| `JIRA_PROJECT_KEY` | none | For example `LO`. | no |
| `JIRA_JQL` | empty | Extra JQL, ANDed to every search (for example `issuetype = Task`). | no |
| `LIST_READY` | `Queued` | Column (Jira: status) lights-out takes cards from. | no |
| `LIST_TRIAGED` | `Triaged` | Shows a card that passed triage. Set to empty to skip. | no |
| `LIST_IN_PROGRESS` | `In Progress` | A card being implemented. | no |
| `LIST_VERIFYING` | `Verifying` | `make check` is running. Set to empty to skip. | no |
| `LIST_REVIEWING` | `Reviewing` | The reviewer is looking at it. Set to empty to skip. | no |
| `LIST_PR_OPENED` | `PR Opened` | A PR is open and not merged yet. Set to empty to skip. | no |
| `LIST_NEEDS_INFO` | `Needs Info` | Unclear or too big; lights-out left questions in a comment. | no |
| `LIST_FAILED` | `Failed` | Checks, review or CI never passed. | no |
| `LIST_DONE` | `Done` | Merged. | no |

In the file, the `LIST_*` settings are the `lists:` mapping (`ready: Queued`, `in_progress: In Progress`, …).

### Using Jira

lights-out can use a Jira **Cloud** project instead of a Trello board (REST API v3; Jira Server and Data
Center are not supported). One Jira project per instance: the stage "columns" are Jira **status names**, and
the `LIST_*` settings map the stages to them. Repository routing uses Jira labels exactly like Trello labels
(`REPO_LABELS`). With `TRACKER=jira` the `TRELLO_*` settings are not needed.

Issues are searched with `project = KEY AND status = "<status>" [AND (JIRA_JQL)] ORDER BY Rank ASC`, so the top
issue of the ready status is handled first. Branches use the lower-cased key (`agent/lo-12-add-filter`).

- **Workflow.** Statuses: Queued → Triaged → In Progress → Verifying → Reviewing → PR Opened → Done, plus
  Needs Info and Failed. Allow transitions from any status ("All" transitions) because the pipeline moves
  issues backwards and sideways. `lights-out setup-board` lists the statuses the workflow is missing but
  **cannot create them**: add them in Jira (Project settings → Workflows).
- **Permissions** the account needs in the project: Browse projects, Edit issues, Transition issues and Add
  comments.
- **`ALLOWED_MEMBERS`** is compared with the account's email address when Jira returns it (it depends on the
  user's profile visibility settings), otherwise with the account id. To find an account id, open the user's
  profile in Jira: it is the last part of the URL (`/jira/people/<account id>`), or call
  `GET /rest/api/3/myself` with the token.
- Webhooks support Trello only for now.

## Repositories

| Name | Default | Description | Secret |
|---|---|---|---|
| `REPO_LABELS` | none | Label to repository map, `label=owner/repo` comma-separated. In the file: `repos:`. Required unless `DEFAULT_REPO` is set. | no |
| `DEFAULT_REPO` | empty | Repository for cards with no repository label (`owner/name`). | no |
| `BASE_BRANCH` | `main` | Branch PRs target and merge into. | no |
| `GITHUB_TOKEN` | none | Personal fine-grained token. Required unless you use a GitHub App. | yes |
| `GITHUB_APP_ID` | none | GitHub App id (with `GITHUB_APP_PRIVATE_KEY_FILE`, instead of `GITHUB_TOKEN`). | yes |
| `GITHUB_APP_PRIVATE_KEY_FILE` | none | Path of the App's `.pem` inside the container. | yes |
| `GIT_AUTHOR_NAME` | `lights-out` | Author name of the commits (with an App: `<slug>[bot]` unless set). | no |
| `GIT_AUTHOR_EMAIL` | `lights-out@users.noreply.github.com` | Author email of the commits. | no |

**Token permissions.** A fine-grained token limited to the target repositories with *Contents*, *Pull
requests* and *Workflows* set to read/write and *Checks* set to read. Optionally add *Actions* set to read so
CI failure logs can be sent to the coder (without it only check summaries are available), and
*Administration* set to read so `doctor` can verify branch protection (without it, `doctor` only warns).

### Using a GitHub App

Instead of a personal token, lights-out can act as a GitHub App: it gets its own identity
(`<app-slug>[bot]`), permissions scoped per repository and short-lived tokens, and it is not tied to a person.

1. Create the App: GitHub → Settings → Developer settings → GitHub Apps → New GitHub App. No webhook is
   needed (untick "Active").
2. Repository permissions: Contents read/write, Pull requests read/write, Checks read, Actions read, Commit
   statuses read, Administration read (for the branch-protection check in `doctor`), Metadata read, and
   Workflows read/write (without it `bootstrap` and any change under `.github/workflows` cannot be pushed).
3. Generate a private key and download the `.pem`. On the host run `chown root:root github-app.pem` and
   `chmod 600 github-app.pem` so the agent user cannot read it.
4. Mount it read-only (see the commented line in `docker-compose.yml`) and set, without `GITHUB_TOKEN`:
   `GITHUB_APP_ID=<id>` and `GITHUB_APP_PRIVATE_KEY_FILE=/run/secrets/github-app.pem`. Setting only one of the
   two, or the App together with `GITHUB_TOKEN`, is a config error.
5. Install the App on every repository in `REPO_LABELS`/`DEFAULT_REPO`, then run `lights-out doctor`. It shows
   the App's slug, whether it is installed on each repository, and the usual push and branch-protection
   checks.

Because the bot is the PR author, a human's approving review on the PR also merges it via the PR watcher (see
[Merging held PRs](how-it-works.md#merging-held-prs)).

## Models and effort

| Name | Default | Description | Secret |
|---|---|---|---|
| `PLANNER_MODEL` | `claude-opus-5-5` | Model for triage. | no |
| `CODER_MODEL` | `claude-sonnet-5-5` | Model for implementation and fixes. | no |
| `REVIEWER_MODEL` | `claude-opus-5-5` | Model for the review. | no |
| `PLANNER_EFFORT` | `high` | Effort for triage: `low`, `medium`, `high`, `xhigh`, `max` or empty (the model's default). | no |
| `CODER_EFFORT` | empty | Effort for the coder, same values. | no |
| `REVIEWER_EFFORT` | `high` | Effort for the reviewer, same values. | no |
| `CODER_MAX_TURNS` | `150` | Maximum agent turns per coder call. | no |
| `CLAUDE_CODE_OAUTH_TOKEN` | none | Token from `claude setup-token`. Use this or `ANTHROPIC_API_KEY`. | yes |
| `ANTHROPIC_API_KEY` | none | Anthropic API key. | yes |

Any other effort value is a config error. Each run records the models and efforts used as `settings` in the
run log and `data.json`.

## Budgets

| Name | Default | Description | Secret |
|---|---|---|---|
| `MAX_TICKET_USD` | `10.0` | Spend limit per card, across all agent calls. | no |
| `MAX_DAY_USD` | `50.0` | Spend limit per day. | no |
| `MAX_FIX_ATTEMPTS` | `3` | Times a failing `make check` goes back to the coder. | no |
| `MAX_CI_FIX_ATTEMPTS` | `2` | Times failing CI goes back to the coder (`0` disables). | no |
| `MAX_REVIEW_ROUNDS` | `2` | Times the reviewer can send issues back to the coder. | no |
| `MAX_PR_REVISIONS` | `3` | Revisions per PR from human feedback on GitHub. | no |

## Policies

| Name | Default | Description | Secret |
|---|---|---|---|
| `ALLOWED_MEMBERS` | empty | Trello usernames (Jira: email or account id), comma-separated, whose queued cards are processed. Empty means any board member; `run` and `doctor` warn. | no |
| `HUMAN_REVIEW_PATHS` | see below | Comma-separated globs; a PR touching one is held for a human. Empty disables path holds. | no |
| `MAX_AUTO_MERGE_LINES` | `400` | Larger changes (added + deleted lines) are held for a human. `0` disables the limit. | no |
| `MERGE_WITHOUT_CI` | `false` | Merge even when the repository has no CI. | no |

Default `HUMAN_REVIEW_PATHS`:

```
.github/**, Dockerfile*, docker/**, Makefile, pyproject.toml, requirements*.txt, setup.py, setup.cfg,
package.json, package-lock.json, yarn.lock, pnpm-lock.yaml, go.mod, go.sum, Cargo.toml, Cargo.lock,
**/migrations/**, **/auth/**, **/*auth*.py
```

See [the merge policy](how-it-works.md#the-merge-policy) and the [Security model](security.md).

## Checks

| Name | Default | Description | Secret |
|---|---|---|---|
| `CHECK_COMMAND` | `make check` | Command the orchestrator runs in the clone as the agent user. | no |
| `CHECK_TIMEOUT_S` | `1200` | Seconds before the check is stopped. | no |
| `CI_TIMEOUT_S` | `1800` | Seconds to wait for GitHub Actions before leaving the PR open. | no |
| `CI_GRACE_S` | `180` | Seconds to wait for CI checks to appear before deciding the repository has no CI. | no |

## Alerts

| Name | Default | Description | Secret |
|---|---|---|---|
| `ALERT_WEBHOOK_URL` | empty (off) | Where to `POST` alerts. | yes |
| `ALERT_EVENTS` | all events | Comma-separated subset of the events below; unknown names are a config error. | no |

Set `ALERT_WEBHOOK_URL` to be told when something needs you. lights-out sends `POST <url>` with the JSON body
`{"text": "lights-out: ..."}` (Slack's incoming-webhook format). Examples:

- Slack: `https://hooks.slack.com/services/...`
- Discord: `https://discord.com/api/webhooks/<id>/<token>/slack` (note the `/slack` suffix)
- Mattermost: `https://<host>/hooks/<id>`

Every message starts with `lights-out:` and names the card (number, title, URL) and the PR when there is one.
The events:

- `failed`: a card failed, with the stage and the first line of the error
- `pr_open`: a PR was opened but not merged (CI failed, CI timeout, no CI, needs human approval)
- `needs_info`: a card was sent to Needs Info
- `budget`: the daily budget (`MAX_DAY_USD`) is used up (once per day)
- `lifecycle`: the service started or is stopping (`run` daemon only)
- `error`: an unexpected exception in the scheduler loop

`lights-out test-alert` sends one test message (ignoring `ALERT_EVENTS`) and says whether it worked; `doctor`
only reports whether alerts are on. The URL is a secret: it is never logged or printed, and the coding agent
never sees it. A failed alert is logged as a warning and never fails a card.

## Health

| Name | Default | Description | Secret |
|---|---|---|---|
| `HEALTH_STALE_S` | `900` | Seconds without a sign of life before `/healthz` reports stale. See [Monitoring](monitoring.md#healthz). | no |

## PR watcher

| Name | Default | Description | Secret |
|---|---|---|---|
| `PR_POLL_SECONDS` | `120` | How often to look at open PRs left for a human (merge command, merged or closed by hand, feedback). `0` disables the watcher. | no |

## Runtime

| Name | Default | Description | Secret |
|---|---|---|---|
| `POLL_SECONDS` | `15` | How often to check the ready column. | no |
| `MAX_PARALLEL_CARDS` | `1` | Experimental. Cards processed at the same time, 1 to 8. See [Parallel cards](how-it-works.md#parallel-cards). | no |
| `DATA_DIR` | `/data` | Where the database, workspaces, reports and run logs live. | no |
| `AGENT_USER` | empty | OS user that runs Claude and the checks (set to `agent` by the Docker image). | no |
| `REPORT_PORT` | `8080` | Port of the dashboard and `/healthz`. | no |
| `WEBHOOK_PORT` | empty (off) | Port of the separate webhook listener. | no |
| `PUBLIC_URL` | empty | Externally reachable base URL, for example `https://lights-out.example.com`. Required with `WEBHOOK_PORT`. | no |
| `TRELLO_API_SECRET` | none | Secret from <https://trello.com/app-key>. Required with `WEBHOOK_PORT`. | yes |
| `GITHUB_WEBHOOK_SECRET` | none | Secret of your choice for GitHub webhooks. Without it `/webhooks/github` answers 404. | yes |
| `LIGHTS_OUT_CONFIG` | `lights-out.yaml` | Path of the configuration file. | no |

### Webhooks (hosted mode)

By default lights-out polls the board every `POLL_SECONDS`. In hosted mode Trello can tell it about changes
right away. Polling stays as the fallback, so raise `POLL_SECONDS` (for example to `300`).

- `WEBHOOK_PORT` is the port of a separate listener. It serves **only** `/webhooks/...` (404 for everything
  else), so the dashboard stays on localhost. Publish the port in `docker-compose.yml` (see the commented
  example) and put a TLS reverse proxy in front; lights-out does not do TLS.
- `PUBLIC_URL` and `TRELLO_API_SECRET` are required. Calls are verified with the `X-Trello-Webhook` HMAC
  signature; bad signatures get 401.
- `lights-out webhooks register` creates (or updates) the board's webhook for `PUBLIC_URL/webhooks/trello`;
  `webhooks list` shows the token's webhooks; `webhooks delete` removes this one.
- `lights-out doctor` checks the settings and that the webhook exists and is active.

A card moved into or created in the ready list, or a comment on a card in Needs Info, wakes the watcher.
Trello only for now; Jira webhooks are not supported. To deploy on a VPS see the
[deployment recipe](https://github.com/davideganna/lights-out/blob/main/deploy/README.md).

#### GitHub webhooks

GitHub can also wake lights-out right away: PR comments, reviews and closes run the PR watcher without
waiting for `PR_POLL_SECONDS`, and a finished check suite ends the CI wait early. The watcher still runs only
when no card is in progress.

- `GITHUB_WEBHOOK_SECRET` needs `WEBHOOK_PORT` and `PUBLIC_URL`. Calls are verified with
  `X-Hub-Signature-256`; bad signatures get 401.
- In the repository: Settings → Webhooks → Add webhook. Payload URL `PUBLIC_URL/webhooks/github`, content type
  `application/json`, the same secret, and "Let me select individual events": Issue comments, Pull requests,
  Pull request reviews, Pull request review comments and Check suites.
- Repositories not in `REPO_LABELS`/`DEFAULT_REPO` are ignored. Polling (`PR_POLL_SECONDS`, the CI poll) stays
  as the fallback.
- With a GitHub App, its own webhook (App settings: webhook URL plus the same secret) can be used instead,
  subscribed to the same events.

## Configuration file

Besides `.env`, lights-out reads an optional YAML file, `lights-out.yaml` in the working directory (`/app` in
the Docker image). Set `LIGHTS_OUT_CONFIG` to use another path. A missing file at the default path is fine; a
missing file at an explicit `LIGHTS_OUT_CONFIG` is a config error. Copy
[`lights-out.example.yaml`](https://github.com/davideganna/lights-out/blob/main/lights-out.example.yaml),
which lists every setting with its default.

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
    `max_auto_merge_lines`, `max_ticket_usd` and `merge_without_ci` can be overridden; any other key is a
    config error. Two entries for the same repository cannot both have overrides. If `REPO_LABELS` is set in
    the environment, it wins: its repositories have no overrides, and `lights-out config` warns that the
    file's are ignored. `lights-out config` shows the overrides as `repos.<label>.<key>` lines.
- `allowed_members`, `human_review_paths` and `alert_events` are YAML lists.
- **Precedence:** an environment variable, if set (even empty), wins over the file, and the file wins over the
  built-in default. Existing `.env`-only setups keep working unchanged.
- **Secrets never go in the file:** `GITHUB_TOKEN`, `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY_FILE`,
  `TRELLO_API_KEY`, `TRELLO_TOKEN`, `JIRA_API_TOKEN`, `TRELLO_API_SECRET`, `GITHUB_WEBHOOK_SECRET`,
  `ALERT_WEBHOOK_URL`, `CLAUDE_CODE_OAUTH_TOKEN` and `ANTHROPIC_API_KEY` in the file are a config error; keep
  them in `.env`.
- Unknown keys (the error lists the valid ones) and wrong types (the error names the key) are config errors.
  Strings are strict: quote numbers that should be text.
- With Docker Compose, uncomment the `./lights-out.yaml:/app/lights-out.yaml:ro` mount in
  `docker-compose.yml` (Compose cannot make a mount optional). In the image `DATA_DIR` and `AGENT_USER` are
  set by the Dockerfile, so the environment overrides those keys. The Dockerfile `HEALTHCHECK` reads
  `REPORT_PORT` from the environment only.
- `lights-out config` prints the effective settings, one per line, with the source (`env`, `file` or
  `default`). Secrets show only as `set` or `not set`. It needs no credentials.
