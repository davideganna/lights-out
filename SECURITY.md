# Security policy

lights-out runs AI agents on your code and merges their work, so security reports are very welcome.

## Reporting a vulnerability

Please don't open a public issue. Use
[private vulnerability reporting](https://github.com/davideganna/lights-out/security/advisories/new) on GitHub and
include the version (`lights-out --version`), what an attacker could do, and steps to reproduce it. Remove any
tokens from logs and transcripts first.

This is a small project without a guaranteed response time.

## Supported versions

Only the latest release gets security fixes while the project is in beta.

## Scope

Of particular interest: ways for a card, comment or repository to reach the orchestrator's tokens, push outside
`agent/*` branches, skip the merge policy or the member allow-list, or bypass the egress allow-list. The
[security model](docs/security.md) describes the intended guarantees and the known limits.
