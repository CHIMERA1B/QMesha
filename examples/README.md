# Examples

Runnable demonstrations of the parts of QMesha that are fully implemented. Each script is
self-contained, and each has been executed against the current code rather than written from
the documentation.

An earlier set of examples imported classes that never existed (`AgenticVCTools`,
`AutoResearchLoop`, `ObsidianWikiTools`, `CouncilRole`) and so failed on import. They have
been replaced, and `tests/test_examples.py` now imports every script in this directory, so
the suite fails if an example drifts from the API again.

## Setup

```bash
pip install -e ".[dev]"
```

Two of the three need no credentials at all.

| Script | Needs a model credential | Shows |
|---|---|---|
| `01_spending_governance.py` | no | Per-action limits, cumulative ceilings, approval escalation |
| `02_council_deliberation.py` | optional | Six-role deliberation; degrades visibly without a credential |
| `03_mcp_tool_discovery.py` | no | Real MCP discovery and invocation against a live server |

## 01 — Spending governance

```bash
python examples/01_spending_governance.py
```

Sends a sequence of spend requests through the policy engine: one denied for exceeding the
per-action limit, one escalated for human approval, two permitted, and a fourth refused
because it would breach the cumulative ceiling even though it is individually small. That
last case is what a per-action limit alone cannot catch.

The closing figure is the point of the example. Denied and escalated requests are absent from
the recorded total, because a refusal must not consume budget.

## 02 — Council deliberation

```bash
python examples/02_council_deliberation.py
python examples/02_council_deliberation.py "Should we adopt a plugin architecture?"
```

Seats the six council roles on a proposal and prints each vote with its confidence and how it
was produced. Six model calls per run.

Worth running **both** with and without `QMESHA_LLM_API_KEY`:

- **With** a credential the roles reason independently and object on different grounds.
- **Without** one every vote is marked `[heuristic]`, the result is flagged `DEGRADED`, and a
  benign proposal returns `DEADLOCKED` with six abstentions rather than a fabricated
  unanimous approval.

The degraded path is deliberately unhelpful. Keyword matching cannot establish that a
proposal is sound, so it declines to imply otherwise. The exception is a proposal that would
weaken human oversight, which is rejected outright: wrongly permitting that costs far more
than wrongly blocking it.

## 03 — MCP tool discovery

```bash
python examples/03_mcp_tool_discovery.py
```

Starts a small MCP server as a subprocess, lists its tools, and calls them over JSON-RPC. The
server is written inline so the protocol traffic is visible rather than hidden behind an SDK.

Also demonstrates the distinction between a tool that ran and failed (`is_error=True`) and a
call that never happened (an exception). Conflating those two is a common source of silent
bugs in agent systems.

## Not represented here

The commerce, agent-mail, agent-rental, and subscription modules ship as modelled interfaces
rather than working integrations, so they have no examples. See the
[implementation status table](../README.md#implementation-status) for what is real, and the
[roadmap](../ROADMAP.md) for what is planned.
