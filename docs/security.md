# Security model

lights-out gives an AI agent write access to a repository and merges its work. The design assumes the agent
can be wrong or manipulated (for example by text in a card), so the safeguards do not depend on the agent
behaving.

## What the orchestrator holds, and what the agent can see

- **Secrets stay with the orchestrator.** It runs as root in the container and is the only process holding
  the GitHub and Trello (or Jira) tokens, the webhook secrets and the alert URL. It removes them from its
  environment at startup.
- **The agent runs as an unprivileged user.** Claude Code, every command it runs, and `make check` run as the
  `agent` user, started through `setpriv` by
  [`docker/claude-as-agent`](https://github.com/davideganna/lights-out/blob/main/docker/claude-as-agent). That
  user cannot read root's environment or files. Keep a GitHub App key `root:root` with mode `600`; `doctor`
  warns if it is not.
- **It only pushes to `agent/*` branches** and changes the base branch only through a squash-merged PR.
- **It merges only after CI passes.** If the repository has no CI, the PR stays open unless
  `MERGE_WITHOUT_CI=true`.

## Branch protection

lights-out merges automatically once CI is green. If the base branch (`BASE_BRANCH`, default `main`) of a
target repository is not protected, nothing stops a direct push or a merge without CI. Set this up on every
target repository (Settings → Branches → add a branch protection rule, or Settings → Rules → Rulesets):

1. Require a pull request before merging.
2. Require status checks to pass before merging, and select the CI jobs. For lights-out itself these are
   `check` and `docker` (from `.github/workflows/ci.yml`).
3. Block force pushes.
4. Do not allow bypassing: tick "Do not allow bypassing the above settings" (or "Include administrators");
   for a ruleset, leave the bypass list empty.

`lights-out doctor` reads both classic protection and active rulesets for the base branch (each repository's
own `base_branch` if it overrides it, else `BASE_BRANCH`) of every repository in `REPO_LABELS` and
`DEFAULT_REPO`:

- Problems (exit 1): no protection, no required status checks, or force pushes allowed.
- Warnings (exit 0): admins not included in classic protection, rulesets (their bypass actors cannot be read
  with a normal token, so check them by hand), and a 403 because the token lacks *Administration: read*.

## The allow-list

With `ALLOWED_MEMBERS` set, a card is processed only if the member who moved it into **Queued** is on the
list; otherwise it goes to Needs Info without any agent call. Comments by other members are left out of what
the agents read (lights-out's own comments are kept). If the list is empty, any board member can queue work,
and anyone who can edit the board can give orders to an agent with merge rights; `run` and `doctor` warn about
it. Set it. `lights-out init` sets it to you, and leaves it empty only if you answer `anyone`.

## The merge policy and risk flags

- **Held for a human.** Even with green CI, a PR is not merged if it touches a path matching
  `HUMAN_REVIEW_PATHS` (CI, dependencies, auth, migrations by default) or changes more than
  `MAX_AUTO_MERGE_LINES` lines. The card stays in PR Opened with a comment listing why. A human approves with
  `/lights-out merge` or an approving review; see [How it works](how-it-works.md#merging-held-prs).
- **Risk flags.** Besides the reviewer agent, a deterministic check of the diff
  ([`agents/risk.py`](https://github.com/davideganna/lights-out/blob/main/src/lights_out/agents/risk.py))
  flags changes that weaken tests or CI: deleted tests, new skip markers, added lint suppressions, lowered
  coverage thresholds. They are passed to the reviewer, which treats them as blocking, and listed in the PR description.
- **Budgets** (`MAX_TICKET_USD`, `MAX_DAY_USD`) and at most 3 attempts per card per day cap what a runaway
  card can cost.

## Dashboard and alerts

- The dashboard links the agents' full transcripts (code and prompts) and has **no login**.
  `docker-compose.yml` publishes it on `127.0.0.1` only. Do not expose it publicly; to view it remotely use an
  SSH tunnel (`ssh -L 8080:localhost:8080 host`) or similar. The webhook listener is a separate port that
  serves only `/webhooks/...` with signature checks.
- `ALERT_WEBHOOK_URL` is a secret (it often embeds a token). It is never logged or printed, `config` shows
  only `set` or `not set`, and the agent never sees it.

## Known limits

- **Network egress is not filtered by default.** The container can reach any host, so a manipulated agent could
  send code it can read to the internet. Turn on the [egress allow-list](#egress-allow-list) to restrict it.
  Until then, run it on a host with a firewall you control, and use a token limited to the target
  repositories.
- **The dashboard has no authentication.** Keep it on localhost.
- The agent can read the cloned repository, including any secrets committed to it.

## Egress allow-list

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
