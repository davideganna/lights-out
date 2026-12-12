# Contributing

Bug reports and pull requests are welcome. For anything larger than a fix, open an issue first so we can agree on
the approach. Report vulnerabilities privately, see [SECURITY.md](SECURITY.md).

## Development

- `make check` runs ruff and the tests, exactly as CI does. It needs Python 3.11 or newer and creates a `.venv`.
- Without a local Python:
  `docker build -f docker/Dockerfile.test -t lights-out-test . && docker run --rm lights-out-test`
- Tests are deterministic and need no network, credentials or Claude calls.
- `make fmt` formats the code.

## Pull requests

- One topic per pull request, with tests for new behaviour.
- Add a line under `Unreleased` in [CHANGELOG.md](CHANGELOG.md), and update `docs/` when a setting or behaviour
  changes. Every setting must be listed in [docs/configuration.md](docs/configuration.md); a test checks it.
- Don't include tokens, board ids or agent transcripts in issues, tests or logs.

By contributing you agree that your work is released under the [MIT license](LICENSE).
