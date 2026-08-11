# Agent reference

This document describes the agents QMesha actually implements, the boundaries the code
enforces on them, and how a decision is reached. It is written to be checkable against the
source: every role, threshold, and category named here exists in
`qmesha/agents/meta_agent.py` or `qmesha/orchestrator.py`.

An earlier version of this file described four "specialist agents" that were never
implemented. They have been removed rather than left as aspirational documentation, since a
manifest that lists agents which do not exist is worse than no manifest.

## What exists

| Component | Implementation | Purpose |
|---|---|---|
| Orchestrator | `qmesha/orchestrator.py` | Classifies a goal, routes it, executes, reflects |
| MetaAgent | `MetaAgent` in `meta_agent.py` | A single role-conditioned reasoner; the unit the council is built from |
| QMesha Council | `QMeshaCouncil` in `meta_agent.py` | Six MetaAgents deliberating independently, then tallied |
| Policy engine | `qmesha/policy_engine.py` | Enforces spending limits before any action runs |

There is no separate class per domain. Domain work is done by the tool modules in
`qmesha/tools/`, invoked by the orchestrator according to the goal's category.

## Orchestrator

The orchestrator is a LangGraph state machine. It classifies an incoming goal, consults
memory, routes to a handler, and records the outcome to the wiki.

Goals are classified into one of seven categories, which map one-to-one onto execution
nodes: `research`, `commerce`, `deal_sourcing`, `council`, `tool_discovery`,
`self_improvement`, `general`. An unclassified goal falls through to the general handler
rather than failing.

Every path that spends money passes through the policy engine. This is a single chokepoint
by design: the previous implementation logged a warning and proceeded, which meant the
governance layer was advisory rather than enforced.

## MetaAgent

A MetaAgent is one reasoner conditioned on a role. Given a topic, it returns a structured
vote: a decision, a confidence, and its reasoning. The response is constrained by a JSON
schema, so a vote is either well-formed or an error, never free text that has to be parsed
optimistically.

Each vote records how it was produced, via `EvaluationMethod`:

- `model` — a language model produced the judgement.
- `heuristic` — no credential was available, so a keyword fallback ran instead.

This distinction is carried through to the final decision, which is marked `degraded` if any
vote came from the fallback. Confidence is capped and the reasoning states plainly that no
substantive review took place. The purpose is that a caller can never mistake a heuristic
for deliberation.

## QMesha Council

The council seats six roles, each of which issues an independent model call:

| Role | Evaluates |
|---|---|
| Strategist | Long-term fit, positioning, opportunity cost |
| Risk Analyst | Downside scenarios, failure modes, mitigations |
| Market Researcher | Demand evidence, comparable outcomes |
| Technical Evaluator | Feasibility, complexity, dependencies, security |
| Ethics Reviewer | Fairness, transparency, third-party impact |
| Financial Analyst | Unit economics, cost, payback |

Calls are issued concurrently. Two thresholds govern the outcome, both constructor
parameters rather than hard-coded values:

- **quorum** (default `0.6`) — the minimum fraction of seated agents that must return a
  usable vote. Agents that error or time out are excluded from the tally *and* counted
  against quorum, so a decision cannot be reached by the subset that happened to succeed.
- **consensus_threshold** (default `0.5`) — the fraction of approvals required to pass.

If quorum is not met the result is `deadlocked`, not a decision inferred from the votes that
did arrive.

### Why roles rather than one call

The design premise is that several role-specialised judgements surface objections a single
general judgement misses. In practice this does happen: on a proposal to let an agent spend
without human approval, the technical evaluator objected on credential-compromise grounds
while the financial analyst objected on liquidity grounds.

That premise is nonetheless **untested** here, and it costs six model calls per
deliberation. Validating it against decisions with known-good outcomes is on the
[roadmap](ROADMAP.md), and if it does not hold the design should change.

## Governance boundaries

The boundaries below are enforced in code, not merely documented.

| Boundary | Where enforced |
|---|---|
| No single action may exceed `max_spend_per_action_usd` | `policy_engine.py` |
| Cumulative spend may not exceed `max_cumulative_spend_usd` | `policy_engine.py` |
| Actions above `require_human_approval_above_usd` are escalated, not executed | `policy_engine.py` |
| Denied and escalated spends are not recorded against budgets | `policy_engine.py` |
| Priced calls from external callers are metered like internal ones | `mcp_servers/qmesha_platform_server.py` |
| No agent modifies its own source | `self_opt/autoresearch_loop.py` |

The last of these is a deliberate limitation. The AutoResearch loop proposes and measures
optimizations but writes findings to the wiki as recommendations for a human, because an
agent that edits and commits its own implementation, gated only by benchmarks it also
controls, has no meaningful check on it. See
[AutoResearch scope](README.md#autoresearch-scope).

## Auditability

Every vote carries its role, decision, confidence, reasoning, and evaluation method. Every
policy decision records what was requested, what was allowed, and why. Both are written to
the Markdown wiki, which stays readable without QMesha, so an audit does not depend on this
software still running.
