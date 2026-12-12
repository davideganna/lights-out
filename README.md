<div align="center">

# ⚡ lights-out

**Tickets in, merged pull requests out.**

Move a Trello card or Jira issue to *Queued* and walk away. Claude agents write the code,
your tests and an independent reviewer check it, and it merges when CI is green.

[![CI](https://github.com/davideganna/lights-out/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/davideganna/lights-out/actions/workflows/ci.yml)
[![Docs](https://github.com/davideganna/lights-out/actions/workflows/docs.yml/badge.svg?branch=main)](https://davideganna.github.io/lights-out/)
[![Release](https://img.shields.io/github/v/release/davideganna/lights-out)](https://github.com/davideganna/lights-out/releases/latest)
[![Image](https://img.shields.io/badge/image-ghcr.io-2496ED?logo=docker&logoColor=white)](https://github.com/davideganna/lights-out/pkgs/container/lights-out)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![License: MIT](https://img.shields.io/github/license/davideganna/lights-out)](LICENSE)

[Quickstart](#quickstart) · [Documentation](https://davideganna.github.io/lights-out/) · [Security](docs/security.md) · [Changelog](CHANGELOG.md)

</div>

![The lights-out dashboard: merge rate, spend, time to merge and runs per day](docs/images/dashboard.png)

<p align="center"><sub>The built-in dashboard, shown with made-up sample data.</sub></p>

## Why lights-out

Many tools stop at "PR opened" and leave the rest to you. lights-out takes the ticket all the way to merged, and is
built around making that safe.

- 🎫 **Your board is the interface.** Trello or Jira Cloud. Unclear card? It asks its questions right there.
- 🔍 **Nobody marks their own homework.** The orchestrator runs your checks itself, and a separate read-only agent
  reviews every change.
- 🛑 **Risky changes wait for a human.** Changes to CI, dependencies, auth or migrations, and large diffs, are held for
  your approval.
- 🔐 **Self-hosted, your own keys.** It runs in your Docker. Agents run as an unprivileged user and never see your
  GitHub or tracker tokens.
- 💸 **A budget, not a surprise.** Spending limits per ticket and per day.
- 📊 **See everything.** Outcomes, cost, timings and full agent transcripts on a local dashboard.

## How it works

```mermaid
flowchart LR
    Q([Queued]) --> T[Triage] --> I[Implement] --> C[Run checks] --> R[Review] --> P[Open PR] --> G[CI green] --> D([Merged])
    T -. unclear .-> N([Needs Info])
    C -. fails .-> I
    R -. issues .-> I
    G -. risky or large .-> H([Waits for you])
```

Every step shows on the card, which ends in **Done** with a link to the pull request. Details are in
[How it works](docs/how-it-works.md).

## Quickstart

> **Status: beta.** Start with a repository you can afford to experiment on, protect its `main` branch
> ([how](docs/security.md#branch-protection)) and keep the budgets low. No evaluation results are published yet.

You need Docker Compose 2.24 or newer, a Trello board, a GitHub token, and a Claude credential (`ANTHROPIC_API_KEY` or
`CLAUDE_CODE_OAUTH_TOKEN`). On Jira, follow [Using Jira](docs/configuration.md#using-jira) instead of step 2. The
commands work in bash, zsh and PowerShell.

1. Get the code and the image:

   ```
   git clone https://github.com/davideganna/lights-out.git
   cd lights-out
   docker compose pull
   ```

2. Run the guided setup. It checks each credential and writes `.env` and `lights-out.yaml`:

   ```
   docker compose run --rm -it -v "${PWD}:/out" lights-out init --out /out
   ```

3. In `docker-compose.yml`, uncomment the `./lights-out.yaml:/app/lights-out.yaml:ro` line.
4. Check everything, then start it:

   ```
   docker compose run --rm lights-out doctor
   docker compose up -d
   ```

5. Write a card, give it its repository label, move it to **Queued**, and watch <http://localhost:8080/>.

> **Keep the dashboard private.** It has no login and links the agents' full transcripts, so it is published on
> `127.0.0.1` only. To view it remotely, use an SSH tunnel: `ssh -L 8080:localhost:8080 host`.

## Documentation

| | |
|---|---|
| [Quick start](docs/quick-start.md) | guided and manual setup, all commands |
| [Writing good cards](docs/writing-cards.md) | what makes a ticket succeed |
| [Configuration](docs/configuration.md) | every setting, Jira, GitHub App, webhooks |
| [Security model](docs/security.md) | what the agents can see, branch protection, egress allow-list |
| [Deploying on a small VPS](deploy/README.md) | HTTPS and webhooks with Caddy |
| [Monitoring](docs/monitoring.md), [Evaluation](docs/evaluation.md), [Troubleshooting](docs/troubleshooting.md) | running it day to day |

## Contributing

Bug reports and pull requests are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md). Please report vulnerabilities
privately, as described in [SECURITY.md](SECURITY.md).

[MIT](LICENSE) licensed.
