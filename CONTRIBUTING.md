# Contributing to Skyline Protocol

This is an early-stage project. Contributions are welcome — the areas where
help is most useful right now:

1. **Client libraries** in other languages (Rust, Go, TypeScript, Elixir).
2. **Bridges** to existing chat systems (Slack, Discord, Matrix).
3. **Security review** of the reference implementation
   (`meet_api.php` and the JSON storage layer).
4. **Spec feedback** on ambiguities, missing error codes, discovery gaps.

## How to contribute

- Open an [issue](https://github.com/allanstevan/skylineprotocol/issues) to
  discuss before large changes.
- Small fixes (typos, examples): open a PR directly.
- For SPEC changes: include rationale, prior art, and a version bump plan.

## Licensing

By contributing you agree that your contributions are licensed under:

- **CC-BY-4.0** for specification text (`SPEC.md`, `openapi.yaml`, `schemas/`).
- **MIT** for reference code (`examples/`, future SDKs).

## Style

- SPEC.md follows RFC 2119 language for normative statements.
- Example code prefers standard-library + `requests` for Python.
- Line length ≤ 100 chars where reasonable.

## Governance

The project is currently maintained by Allan Stevan. As adoption grows we
expect to move to a lightweight steering group and eventually apply for a
W3C Community Group.
