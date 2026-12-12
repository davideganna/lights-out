# Quick start

You need Docker with Compose 2.24 or newer, a Trello board (or a Jira Cloud project), a GitHub repository and
a Claude credential. The commands work in bash, zsh and PowerShell (on Windows, use Docker Desktop).

lights-out is in beta: start with a repository you can afford to experiment on, and
[protect its base branch](security.md#branch-protection) first.

1. Get the code and the published image:

    ```
    git clone https://github.com/davideganna/lights-out.git
    cd lights-out
    docker compose pull
    ```

    To build the image from your checkout instead, run `docker compose build`.
2. Run the guided setup:

    ```
    docker compose run --rm -it -v "${PWD}:/out" lights-out init --out /out
    ```

    It asks for your Trello key and token and picks the board, asks for a GitHub token and the repositories
    (with a Trello label each), asks for the Claude credential, and checks each one right away. It also asks who may queue cards: the
    default is only you, and opening it to the whole board takes an explicit `anyone`. It then writes
    `.env` (mode 600, the secrets) and `lights-out.yaml` (everything else), and offers to create the board
    columns and labels and to bootstrap empty repositories. It refuses to overwrite existing files unless you
    pass `--force`, and Ctrl-C before the end writes nothing.
3. In `docker-compose.yml`, uncomment the `./lights-out.yaml:/app/lights-out.yaml:ro` line.
4. Check everything: `docker compose run --rm lights-out doctor`
5. Start it: `docker compose up -d`. From then on, moving a card to **Queued** starts the agent.
   (`docker compose run --rm lights-out run-once` processes what is queued now and exits.)

Then write a card (see [Writing good cards](writing-cards.md)), give it a repository label, and move it to
**Queued**. When the PR is merged the card moves to **Done**.

## Manual setup

Instead of `init`, do it by hand in your clone:

1. Credentials: copy [`.env.example`](https://github.com/davideganna/lights-out/blob/main/.env.example) to
   `.env` and fill it in. Other settings can go in `.env` or in `lights-out.yaml` (see
   [Configuration file](configuration.md#configuration-file)).
    - A Claude credential: `ANTHROPIC_API_KEY`, or `CLAUDE_CODE_OAUTH_TOKEN` from `claude setup-token`.
    - Trello: get the API key at <https://trello.com/power-ups/admin> (create a Power-Up, then "API key"),
      then generate a token from the link on that page. Set `TRELLO_BOARD_ID`.
    - `REPO_LABELS`: which repositories lights-out may work on, keyed by Trello label, for example
      `REPO_LABELS=web=acme/website,api=acme/api`. See [Choosing the repository](how-it-works.md#choosing-the-repository).
    - `ALLOWED_MEMBERS`: Trello usernames (without `@`) allowed to queue cards, for example
      `ALLOWED_MEMBERS=alice,bob`. Strongly recommended; see the [Security model](security.md).
    - GitHub: a token (see [Repositories](configuration.md#repositories)) or a GitHub App.
    - Optional: models, effort, budgets and policies; see the [Configuration](configuration.md) reference.
2. Get the image and check:

    ```
    docker compose pull && docker compose run --rm lights-out doctor
    ```

    `docker compose pull` uses the published image `ghcr.io/davideganna/lights-out:latest` (no local build).
    `docker compose build` builds from your checkout instead, for local changes or unreleased code. To pin a
    release, change the `:latest` tag in `docker-compose.yml` to a version such as `:0.1.0`. `doctor` also
    checks the Claude credentials with a tiny real request, well under one cent. If you set
    `ALERT_WEBHOOK_URL`, send a test message with `docker compose run --rm lights-out test-alert`.
3. Create any missing board columns and repository labels:
   `docker compose run --rm lights-out setup-board`
4. If a repository is empty, give it a first commit (a CI workflow running `make check`, a Makefile and a
   `CLAUDE.md` with conventions): `docker compose run --rm lights-out bootstrap <label>`
5. Start it: `docker compose up -d`.

To run on a small server with HTTPS and webhooks, see the
[deployment recipe](https://github.com/davideganna/lights-out/blob/main/deploy/README.md).

## Commands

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
| `webhooks register\|list\|delete` | manage the Trello webhook (see [Webhooks](configuration.md#webhooks-hosted-mode)) |
| `report` | regenerate today's HTML report |
| `eval`, `eval-report` | evaluation, see [Evaluation](evaluation.md) |
| `--version` | print the version |
