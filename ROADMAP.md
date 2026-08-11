# Roadmap

This roadmap reflects the implementation status recorded in the
[README](README.md#implementation-status). It is deliberately specific about what is not yet
built, because a roadmap that describes finished work as forthcoming, or unfinished work as
done, is of no use to anyone deciding whether to depend on this project.

Items are grouped by the question they answer rather than by date. No delivery dates are
given for work that has not started.

## Near term

### Complete the partially-implemented integrations

The AgentMail integration has real HTTP paths but has never been exercised against the live
service, so its error handling is unproven. The immediate work is a recorded-interaction
test suite against the real API surface, so that the integration either works or fails
loudly rather than silently degrading.

The subscription path wires up Stripe checkout but falls back to a placeholder URL on any
failure, which is the wrong behaviour for a payment flow: a caller cannot distinguish a real
checkout link from a dead one. This should surface the failure instead.

### Replace the modelled interfaces

`RentAnAgent` and the VC layer currently return static fixtures. Both are shaped as though
they call external services, and neither does. The options are to implement them against a
real counterparty or to remove them from the public surface. Implementing agent rental
against MCP-exposed agents is the more coherent choice, since the MCP client already
provides discovery and invocation.

### Settlement for metered spending

Metering, budgets, and revenue-share arithmetic are real, but nothing settles. Connecting
the metering ledger to an actual payment rail is the remaining piece, and it must route
through the existing policy chokepoint rather than around it.

## Medium term

### Broaden MCP conformance

The client implements protocol revision `2026-07-28` for stdio and Streamable HTTP, with
negotiation fallback for revisions `2025-03-26` through `2025-11-25`. Remaining gaps:

- Server-initiated requests, including sampling and elicitation
- Resource and prompt primitives, as only tools are currently supported
- OAuth-protected remote servers

### Memory layer scale

Markdown remains the source of truth, which is the property that makes the knowledge base
portable, but the vector and graph indices are rebuilt rather than updated incrementally.
This is fine for a few thousand notes and will not hold beyond that. Incremental indexing
and a benchmark that establishes where the current approach breaks down are both needed.

### Deliberation cost control

A council deliberation issues one model call per seated role, so a six-role council costs
six calls. Useful reductions without abandoning genuine independence:

- Caching votes for proposals that are textually near-identical
- Seating a subset by default and escalating to the full council only when the subset
  disagrees
- Recording per-role cost so an operator can see what governance is costing

## Longer term / open questions

### Evaluating whether deliberation actually helps

The council is designed on the premise that several role-specialised judgements produce
better decisions than one general judgement. That premise is untested here. It needs a
benchmark of decisions with known-good outcomes, comparing a single call against the full
council. If the premise does not hold, the design should change.

### Governance beyond spending

The policy engine governs money because money is easy to quantify. The harder and more
interesting cases — irreversible actions, actions affecting third parties, actions that are
individually harmless but harmful in aggregate — are not modelled at all.

### Multi-operator deployments

Everything currently assumes a single operator with a single budget and one approval queue.
Shared deployments would need per-principal budgets, delegation, and an audit log designed
for review by someone other than the person who configured it.

## Non-goals

**Self-modifying code.** The AutoResearch loop will not be extended to edit and commit its
own implementation. An agent that changes its own source, gated only by benchmarks it also
controls, has no meaningful check on it. Findings stay recommendations, with a human at the
commit boundary. See [AutoResearch scope](README.md#autoresearch-scope).

**A hosted service.** QMesha is a library and a server you run. Local-first memory is a
deliberate design property, not a limitation to be fixed by moving state into someone else's
database.

**Framework breadth for its own sake.** Interoperability comes from implementing MCP
properly rather than from adding one bespoke adapter per vendor.

## Contributing to the roadmap

Items marked *modelled interface* in the README are the most useful place to start, since
the interfaces are already defined and the tests describe expected behaviour. See
[CONTRIBUTING.md](CONTRIBUTING.md). If you want to take on something here, please open an
issue first so that effort is not duplicated.
