# lights-out

**Develop your repository from Trello tickets.** lights-out is a self-hosted orchestrator you point at your
own GitHub repository and Trello board (or Jira Cloud project). Write cards in *To Do*; the moment you move
one to *Queued*, Claude agents triage it, implement it, run the checks, review the change, open a pull request
and merge it when CI is green. Whatever happens, the card gets a comment.

## What lights-out should be known for

- **The tracker drives the work.** Product people stay in Trello or Jira.
- **Self-hosted, bring your own keys.** Code and credentials stay on your infrastructure.
- **Auto-merge you can trust.** Most tools stop at "PR opened"; lights-out merges, so safety and measured
  reliability come before new features.

## Where to go next

- [Quick start](quick-start.md): from nothing to your first merged card with Docker Compose.
- [How it works](how-it-works.md): the stages, board columns, budgets and the merge policy.
- [Configuration](configuration.md): every setting.
- [Security model](security.md): what the orchestrator holds and what the agent can see.
- [Writing good cards](writing-cards.md): what triage needs.
- [Monitoring](monitoring.md), [Evaluation](evaluation.md) and [Troubleshooting](troubleshooting.md).
