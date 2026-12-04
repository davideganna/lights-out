# Troubleshooting

Run `docker compose run --rm lights-out doctor`. It prints one block per check and ends with `OK` (exit 0) or
`Problems found` (exit 1). Lines marked WARNING do not fail it.

| Output | Meaning and fix |
|---|---|
| `Configuration error: ...` (exit 2) | A setting is missing or invalid, for example no `TRELLO_API_KEY`, both `GITHUB_TOKEN` and a GitHub App, no `REPO_LABELS`/`DEFAULT_REPO`, or an unknown key in `lights-out.yaml`. The message names the setting. `lights-out config` shows the effective values. |
| `Claude: FAILED: ...` | The credential is missing, wrong or expired. Set `ANTHROPIC_API_KEY`, or a fresh `CLAUDE_CODE_OAUTH_TOKEN` from `claude setup-token`. |
| `Trello: FAILED` / `Jira: FAILED` | Wrong key, token, board id or Jira credentials, or no network access. |
| `missing lists [...]: run lights-out setup-board` | The board lacks some columns; `setup-board` creates them. |
| `missing statuses [...]` (Jira) | The project's workflow lacks statuses. Add them in Project settings → Workflows; lights-out cannot create them. See [Using Jira](configuration.md#using-jira). |
| `transitions not checked` / missing transitions (Jira) | The account cannot move issues between statuses. Allow "All" transitions and grant Transition issues. |
| `GitHub [label]: repo FAILED` | The token cannot see the repository. Include it in the token's repositories. |
| `token cannot push to this repository` | The token lacks *Contents: write* (or you are not a collaborator). |
| `App not installed` | The GitHub App is not installed on that repository. Install it. See [Using a GitHub App](configuration.md#using-a-github-app). |
| `App cannot push to this repository` | The App lacks *Contents: write*. |
| `branch protection: MISSING` | The base branch is not protected. See [Branch protection](security.md#branch-protection). This is a problem (exit 1). |
| `no required status checks` / `force pushes allowed` | Also problems: require the CI jobs, and block force pushes. |
| `branch protection: WARNING: could not read protection` | The token lacks *Administration: read* (403). Add it, or check protection by hand. |
| `WARNING: admins are not included` | Classic protection does not apply to admins; tick "Include administrators". |
| `WARNING: rulesets' bypass actors can't be read` | Rulesets are in use; check by hand that nobody can bypass them. |
| `GitHub App key: WARNING` | The `.pem` is readable by the agent: `chown root:root` and `chmod 600` it. |
| `Allowed members: WARNING: ALLOWED_MEMBERS is empty` | Any board member can queue work. Set `ALLOWED_MEMBERS`. |
| `Webhooks: MISSING` / `INACTIVE` | Run `lights-out webhooks register`. Check `PUBLIC_URL` and that the port is reachable. |
| `TRELLO_API_SECRET: NOT SET` | Required when `WEBHOOK_PORT` is set. |

## /healthz says unhealthy for a one-off container

Only the `run` command serves `/healthz`. A container started with `docker compose run` (`doctor`,
`run-once`, `setup-board`) has no server, so Docker shows it as unhealthy. This is expected; see
[Monitoring](monitoring.md#healthz).

## A card does nothing

Check that it is in the ready column, has exactly one repository label, was moved by an allowed member and
that the daily budget is not used up (`MAX_DAY_USD`; a card is retried at most 3 times a day). The dashboard
shows each run and its transcripts.
