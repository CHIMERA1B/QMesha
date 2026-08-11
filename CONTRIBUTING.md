# Contributing to QMesha

Thank you for considering a contribution. QMesha is an open agentic platform, and it improves
fastest when people outside the core team put it under real load and report what breaks.

## Ways to contribute

You do not need to write code to be useful here. Reporting a confusing error message, documenting
a setup step that did not work on your platform, or describing an orchestration pattern QMesha
handles badly are all genuinely valuable. If you are looking for a place to start, issues labelled
`good first issue` are scoped to be approachable without deep familiarity with the codebase.

## Development setup

QMesha targets Python 3.11 and above. Clone the repository and install it in editable mode with
the development extras:

```bash
git clone https://github.com/CHIMERA1B/QMesha.git
cd QMesha
pip install -e ".[dev]"
cp .env.example .env
```

The `.env` file holds API keys and configuration. Every setting is documented in `.env.example`
and uses the `QMESHA_` prefix. Initialize the knowledge vault before running the platform:

```bash
cp -r templates/vault/ data/vault/
```

## Before you open a pull request

Run the full check suite locally. Continuous integration runs the same commands, so passing
locally means you should pass in CI:

```bash
make check
```

That target runs the linter (`ruff`), the type checker (`mypy` in strict mode), and the test suite
(`pytest`). Individual steps are available as `make lint`, `make typecheck`, and `make test`, and
`make format` will apply formatting fixes automatically.

The following table summarizes what is expected of a contribution:

| Requirement | Detail |
|---|---|
| Tests | New behavior needs a test. Bug fixes should include a test that fails before the fix. |
| Types | The codebase runs `mypy --strict`; annotate new functions fully. |
| Line length | 100 characters, enforced by `ruff`. |
| Commit messages | Conventional Commits style, for example `feat:`, `fix:`, `docs:`, `refactor:`. |
| Scope | Prefer several small, reviewable pull requests over one large one. |

## Pull request process

Open your pull request against `main` with a description of what changed and why. If it addresses
an existing issue, reference it. Describe how you verified the change, since reviewers cannot
always reproduce agent behavior easily. Pull requests need at least one maintainer approval and
passing CI before merge. If a change alters public API surface or default behavior, say so
explicitly in the description so it can be noted in release notes.

Maintainers aim to give an initial response within a week. If a pull request goes quiet, a polite
ping is welcome rather than rude.

## Architectural conventions

QMesha separates concerns along module boundaries that are worth preserving. Tool integrations
live in `qmesha/tools/` and expose MCP-compatible interfaces. Orchestration logic belongs in
`qmesha/orchestrator.py` and should remain agnostic about which specific tools exist. Anything
that spends money or takes a consequential action must route through the policy engine in
`qmesha/policy_engine.py` rather than bypassing it, because the human-on-the-loop guarantee
depends on that being the single chokepoint.

Memory backends should keep the plain-Markdown representation authoritative. Vector and graph
indices are derived artifacts and must be rebuildable from the Markdown vault, so that a user's
knowledge base is never trapped inside QMesha.

## Licensing of contributions

QMesha is released under the Apache License 2.0. By submitting a contribution you agree that it
is licensed under the same terms, including the patent grant in Section 3 of the license. Do not
submit code you do not have the right to license this way.

## Code of conduct

Participation is governed by [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md). Please read it.
