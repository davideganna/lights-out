# Monitoring

## Dashboard

A live dashboard at <http://localhost:8080/> shows what the agent is doing and how well it is doing it: runs
per day by outcome, merge rate, spend and cost per merged card, time and cost per stage, where unmerged runs
stopped, cost vs. duration, per-repository numbers, and every run with its stage timeline. Filter by time
range, repository, outcome or text; every chart has a table view. It refreshes every 15 seconds and needs no
internet access.

!!! warning
    The dashboard links the agents' full transcripts (code and prompts) and has no login.
    `docker-compose.yml` publishes it on `127.0.0.1` only. Do not expose it publicly; to view it remotely use
    an SSH tunnel (`ssh -L 8080:localhost:8080 host`) or similar.

## Transcripts

Each run on the dashboard links the transcripts of its agent calls (triage, coder, reviewer), so you can see
what the agent was asked and what it did. The port is `REPORT_PORT`.

## Alerts

Set `ALERT_WEBHOOK_URL` to get a Slack-compatible message when a card fails, a PR needs a human, a card needs
info, the daily budget is used up, or the service starts or stops. See [Alerts](configuration.md#alerts) for
the events and examples, and run `lights-out test-alert` to check the URL.

## /healthz

The dashboard server answers `GET /healthz` with JSON:

```json
{"status": "ok", "last_beat": "2026-01-01T12:00:00+00:00", "age_s": 12, "current_card": "20", "stage": "ci",
 "cards": [{"card": "20", "stage": "ci"}]}
```

It returns HTTP 200 while the last sign of life is at most `HEALTH_STALE_S` seconds old (default 900) and HTTP
503 with `"status": "stale"` otherwise. `current_card` and `stage` are `null` when idle.
`cards` lists every card in progress (more than one with `MAX_PARALLEL_CARDS`); `current_card` is the oldest.

What counts as a beat: each poll of the Queued list, each stage change, each poll while waiting for CI, and
every 60 seconds while a card is being processed (so long agent calls stay alive).

- `docker ps` shows `healthy`/`unhealthy` (the image has a `HEALTHCHECK` that calls `/healthz`), and
  `docker inspect --format '{{.State.Health.Status}}' <container>` prints it. Compose's
  `restart: unless-stopped` does not restart an unhealthy container; it only restarts one that exited.
- An external uptime monitor must run on the same host (`http://127.0.0.1:8080/healthz`) or reach it through a
  reverse proxy, because the dashboard port is published on localhost only.
- Limitation: blocking stages (`make check`, up to `CHECK_TIMEOUT_S`, default 1200) do not beat. If your
  checks run long, set `HEALTH_STALE_S` above `CHECK_TIMEOUT_S`.
- Only the `run` command serves `/healthz`, so one-off `docker compose run` containers show as unhealthy.
