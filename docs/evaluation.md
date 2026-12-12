# Evaluation

`lights-out eval` runs the real pipeline (real Claude agents, real `make check`, real review) on the sample
tickets in `eval/tasks/` against a small sample repository (`eval/sample-repo/`), without Trello or GitHub.
Afterwards it checks the merged result with acceptance tests the agents never saw. **It costs real money**:
every task makes real Claude calls, and `--max-usd` (default 30) stops the run before a task starts once that
much has been spent.

```
docker compose run --rm -v "$PWD/eval-results:/app/eval-results" lights-out eval [--tasks id1,id2] [--repeat N] [--out DIR] [--max-usd X]
```

Results go to `DIR/results.json` (default `eval-results/<UTC timestamp>/`), with a line per task on stdout.
The eval database, workspaces and agent transcripts also live in `DIR`, never in `/data`. The exit code is 0
whenever the evaluation completes, whatever the pass rate. A task is a directory with `task.toml`, hidden
`acceptance/` tests, an optional `setup.patch` and an optional `solution.patch` (a reference solution used
only by the repository's own tests and never shown to agents); see the existing ones in
[`eval/tasks`](https://github.com/davideganna/lights-out/tree/main/eval/tasks).

`lights-out eval` also prints a metrics summary and writes `report.md` next to `results.json`. To report on
results (or compare with a baseline; exit code 1 on a regression of more than 10 points in success or false
proceed rate):

```
lights-out eval-report RESULTS [RESULTS ...] [--baseline BASELINE] [--markdown OUT.md]
```

## In CI

No results are published yet. To publish a run, download its `eval-results` artifact, run `lights-out eval-report` with
`--markdown eval/RESULTS.md` and commit that file. To make the run the baseline, copy its `results.json` to
`eval/baseline.json`. CI never pushes to the repository.

- **Manually:** Actions → Eval → Run workflow, with the inputs `tasks`, `repeat` and `max_usd`.
- **`run-eval` label:** on same-repository PRs that change `src/lights_out/agents/` or
  `src/lights_out/core/config.py`, the eval runs when the label is added and on each new push while it stays
  on. It never runs on forks. It posts or updates one PR comment with the report and fails on a regression
  against `eval/baseline.json`.
- **Repository secret:** add `CLAUDE_CODE_OAUTH_TOKEN` (or `ANTHROPIC_API_KEY` as a fallback).
- **Cost:** a full run costs real money (roughly a dollar or more per task), so it never runs on every push.
