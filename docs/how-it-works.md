# How it works

Cards are handled one at a time, top first. For each card:

1. **Triage** (Opus, read-only): is this clear, PR-sized work? Any kind of ticket is fine: features, bug
   fixes, refactors, setup, tests, docs. If it is unclear or too big, the agent comments its questions on the
   card and moves it to **Needs Info**.
2. **Implement** (Sonnet): writes the code and tests in a fresh clone on branch `agent/<id>-<slug>`.
3. **Check**: the orchestrator runs `make check` itself (`CHECK_COMMAND`). If it fails, the output goes back to
   the coder, up to `MAX_FIX_ATTEMPTS` times.
4. **Review** (Opus, read-only, separate context): approves, or sends issues back to the coder, up to
   `MAX_REVIEW_ROUNDS` times.
5. **Deliver**: pushes the branch, opens a PR, waits for GitHub Actions and **squash-merges when CI is
   green**, then comments the PR link on the card and moves it to **Done**. If CI fails, the logs go back to
   the coder, which fixes and pushes again, up to `MAX_CI_FIX_ATTEMPTS` times (default 2, `0` disables).

```
Trello Queued ─► triage ─► implement ─► make check ⟲ fix ─► review ⟲ revise ─► PR ─► CI ─► merge ─► Done
                  │                         │                │                     │
                  └── unclear / too big    └─ still failing └─ still rejected     └─ CI red: PR left open
                                     ▼             ▼                 ▼                     ▼
                                                 Trello Needs Info (with a comment)
```

## Card lifecycle

```
To Do ─► Queued ─► Triaged ─► In Progress ─► Verifying ─► Reviewing ─► PR Opened ─► Done
(you)    (you)      triage      implement      make check    review       PR open,     merged
                                                                          waiting CI
              side columns:  Needs Info   Failed
```

- **To Do** is your own backlog column, not a configured list. **Queued** (`ready`) is the one you move cards
  into to start work. The other column names are the `lists:` settings (see [Configuration file](configuration.md#configuration-file)).
- **Needs Info**: the ticket is unclear or too big, it has no or several repository labels (see
  [Choosing the repository](#choosing-the-repository)), or the member who queued it is not in `ALLOWED_MEMBERS`.
  The card gets a comment; answer it and move the card back to Queued.
- **Failed**: checks or review that never pass, and other errors, with a comment. If a CI failure, a CI timeout or
  a repository without CI (and `MERGE_WITHOUT_CI` off) stops delivery, the PR is left open and the card goes to
  Failed too. Setting the `failed` list to `""` sends these cards to Needs Info instead. A PR closed without merge
  also moves its card to Failed.
- **PR Opened**: the PR is open and waiting for CI, or CI is green but a human must approve it (risky or large
  change, see [The merge policy](#the-merge-policy) and [Merging held PRs](#merging-held-prs)).
- Cards left mid-flight by a restart go back to Queued (see [Crash recovery](#crash-recovery-and-graceful-shutdown)).

`lights-out setup-board` creates missing columns.

By default lights-out polls the Queued column every `POLL_SECONDS` (15). Polling needs no public URL and
exposes nothing. If you host it publicly, webhooks can wake it immediately; see
[Webhooks](configuration.md#webhooks-hosted-mode).

## Parallel cards

**Experimental:** this is covered by automated tests but has little real-world use yet.

By default cards are handled one at a time. With `MAX_PARALLEL_CARDS` set to 2–8, up to that many run at once,
top first. Each card gets its own agent user (`agent`, `agent2`, …, created by the Docker image) and its own
workspace that the other cards' agents can't read, so one card's checks can't touch another's files.

- The daily budget is shared: a new card starts only if `MAX_DAY_USD`, minus today's spend and the most the
  running cards may still spend (`MAX_TICKET_USD` each), leaves enough.
- Cards are still independent: two cards that change the same files may conflict. The second one to merge rebases
  onto the first (see the merge policy below), and a conflict it can't resolve fails the card.
- Held PRs are followed up, and PR revisions run, only while no card is in progress.
- `run-once` still handles one card at a time.
- Each running card shows in `/healthz` (see [Monitoring](monitoring.md#healthz)).

## Budgets and attempts

- `MAX_TICKET_USD` per card, enforced across all agent calls, and `MAX_DAY_USD` per day.
- A card re-queued after failing is retried at most 3 times a day.
- Fix, CI-fix, review and revision limits are in [Budgets](configuration.md#budgets).

## Crash recovery and graceful shutdown

- Cards left mid-flight by a restart go back to Queued with a comment.
- A normal stop (SIGTERM, Ctrl-C, `docker compose stop`) stops taking new cards and puts the current card
  back right away if it is in an agent stage. Blocking stages (checks, and delivery: push, PR, CI wait,
  merge) run to the end instead; if that takes longer than the 30 s `stop_grace_period` (for example while
  waiting for CI), Docker kills the process and the crash recovery above applies.

## The merge policy

lights-out merges only after CI passes. If the repository has no CI, it leaves the PR open unless
`MERGE_WITHOUT_CI=true`. Even with green CI, the PR is **held for a human** (the card stays in PR Opened, with
a comment listing why) if it touches a path matching `HUMAN_REVIEW_PATHS` (CI, dependencies, auth,
migrations; see [Policies](configuration.md#policies) for the defaults) or changes more than
`MAX_AUTO_MERGE_LINES` lines (added + deleted, default 400). Set `HUMAN_REVIEW_PATHS=` (empty) to disable
path holds and `MAX_AUTO_MERGE_LINES=0` to disable the size limit.

## Merging held PRs

A PR held for human approval (or left open after a CI problem) is followed up by lights-out. GitHub does not
let an author approve their own PR, and lights-out opens PRs with the owner's personal token (with a
[GitHub App](configuration.md#using-a-github-app) the bot is the author, so a review works too), so approval
can be a comment:

- Comment exactly `/lights-out merge` (surrounding whitespace is ignored) on the PR. It counts only if it was
  posted after the PR's latest commit by a user with write, maintain or admin access to the repository.
  Comments starting with lights-out's own marker never count.
- An approving review from another user with write access (not the PR author) on the latest commit counts too.
- CI on the latest commit must be green; otherwise lights-out replies on the PR with the reason and does not
  merge. Post the command again once CI is green: each command is acted on only once.
- On success the PR is squash-merged, the branch deleted and the card moved to Done. This overrides the merge
  policy hold, since a human approved.
- PRs merged by hand are synced (card to Done, run `merged`); PRs closed without merging move the card to
  Failed and send a `pr_open` alert. A card is moved only if it is still in PR Opened (the run is updated
  either way), and the `agent/*` branch is deleted after a human merge.

The watcher runs only when no card is in progress, at most every `PR_POLL_SECONDS` (default 120), and once at
startup. `PR_POLL_SECONDS=0` disables it.

## Asking for changes on a lights-out PR

To get a change on a PR lights-out opened, say so on GitHub:

- comment on the PR, leave comments on specific lines of the diff, or submit a review with comments or changes
  requested (review bodies count; approvals alone do not).
- Only feedback from users with write, maintain or admin access counts, posted after the PR's latest commit.
  lights-out's own messages and the `/lights-out merge` command are never feedback; the command is checked
  first, so a PR with an approval is merged rather than revised.

lights-out then starts a revision run (it shows on the dashboard): the card moves to In Progress, a fresh
coder session gets the ticket, the current diff and the feedback, and checks, review and delivery run as for a
new card. A PR that is held for human approval stays held if the merge policy still requires it. When done,
lights-out replies on the PR with a summary and the comments it addressed. Each comment triggers a revision
only once. If a revision fails, the PR is left as it was and the error is posted on the PR and the card.

`MAX_PR_REVISIONS` (default 3) limits revisions per PR; after that lights-out says on the PR that a human
needs to take over and stops revising it. Revisions count towards `MAX_DAY_USD` and the 3 attempts per card
per day; feedback that arrives when either limit is reached is picked up once it clears.

## Choosing the repository

The board decides which repository each card is about, through labels. `REPO_LABELS` maps a label to a
repository:

```
REPO_LABELS=web=acme/website,api=acme/api
```

A card labelled **web** is implemented in `acme/website`. Other labels (bug, urgent, …) are ignored. A card
with no repository label, or with two, goes to **Needs Info** with a comment listing the valid labels, unless
`DEFAULT_REPO` is set, in which case unlabelled cards go there. Only repositories listed in `REPO_LABELS` or
`DEFAULT_REPO` can ever be touched, and the GitHub token must cover all of them (`doctor` checks this).
