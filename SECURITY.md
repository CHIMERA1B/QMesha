# Security Policy

## Supported versions

QMesha is at an early stage of development. Security fixes are applied to the `main` branch and
included in the next release. Only the most recent release line receives security updates.

| Version | Supported |
|---|---|
| 1.0.x | Yes |
| < 1.0 | No |

## Reporting a vulnerability

Please do not report security vulnerabilities through public GitHub issues, discussions, or pull
requests.

Report vulnerabilities privately through
[GitHub Security Advisories](https://github.com/CHIMERA1B/QMesha/security/advisories/new). This
creates a private channel visible only to the maintainers until a fix is ready to disclose.

A useful report generally includes the affected component or file, the QMesha version or commit,
the steps required to reproduce the issue, and your assessment of the impact. If you have a
suggested fix, it is welcome but not required.

You can expect an acknowledgement within five working days. Maintainers will confirm whether the
issue is reproducible, agree an approximate remediation timeline with you, and credit you in the
advisory unless you prefer otherwise. Please allow a reasonable period for a fix before any public
disclosure, and coordinate the timing with the maintainers.

## Threat model and areas of particular concern

QMesha orchestrates autonomous agents that invoke external tools and, in some configurations, spend
money. The following areas carry elevated risk and are of particular interest to us:

**Policy engine bypass.** The human-on-the-loop policy engine in `qmesha/policy_engine.py` is the
single chokepoint for consequential actions, including spending limits and approval flows. Any path
by which an agent can take a governed action without passing through the policy engine, or can
cause the engine to approve an action that should have been blocked, is a high-severity issue.

**Prompt injection leading to tool misuse.** QMesha discovers and invokes tools dynamically via
MCP, and agent inputs may include untrusted content retrieved from external sources. Reports
demonstrating that untrusted content can induce the orchestrator to invoke tools outside the
intended scope, escalate its own permissions, or exfiltrate credentials are in scope.

**Credential and configuration exposure.** Configuration is supplied through environment variables
prefixed with `QMESHA_`, including third-party API keys. Any path that writes secrets into the
Markdown vault, logs, traces, or error messages should be reported.

**Memory and vault integrity.** The Markdown vault is authoritative, with vector and graph indices
derived from it. Path traversal or arbitrary file write through wiki operations would be a
significant issue.

**Server surface.** The MCP server exposes HTTP endpoints via FastAPI, including `/tools/call` and
`/orchestrate`. Authentication weaknesses, request forgery, and unbounded resource consumption
against these endpoints are in scope.

## Out of scope

Reports that amount to the inherent behavior of large language models, such as a model producing
low-quality or undesirable output when explicitly instructed to do so by an authorized operator,
are generally not treated as vulnerabilities. Vulnerabilities in third-party dependencies should be
reported upstream, though we appreciate being told so we can update our pinned versions. Findings
that require an attacker to already have full control of the host or the operator's credentials are
also normally out of scope.

## Operational guidance for users

QMesha is capable of taking autonomous actions with real-world consequences. Run it with the
narrowest credentials that will accomplish your task, set conservative spending limits in the
policy engine, and keep human approval enabled for consequential actions until you have
established confidence in a given workflow. Treat the platform as pre-production software.
