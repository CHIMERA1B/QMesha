<!-- mcp-name: io.github.chimera1b/qmesha -->

# QMesha

**An MCP server that puts a governance layer in front of agent tool use.** Spending limits
that actually refuse, decisions recorded with the reasoning that produced them, and memory
that stays in plain Markdown files you can read without QMesha installed.

[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](https://opensource.org/licenses/Apache-2.0)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![CI](https://github.com/CHIMERA1B/QMesha/actions/workflows/ci.yml/badge.svg)](https://github.com/CHIMERA1B/QMesha/actions/workflows/ci.yml)
[![Tests](https://img.shields.io/badge/tests-338%20passing-brightgreen.svg)](#development)
[![Typed](https://img.shields.io/badge/mypy-strict-blue.svg)](#development)
[![MCP](https://img.shields.io/badge/MCP-2026--07--28-purple.svg)](https://modelcontextprotocol.io)

## What problem this solves

Giving an agent a payment method or a tool that costs money means trusting a prompt not to
overspend. QMesha replaces that trust with enforcement: every priced action passes through a
policy engine before it executes, and a refusal returns an error explaining which limit
applied rather than proceeding and reporting success.

Real output from [`examples/01_spending_governance.py`](examples/01_spending_governance.py):

```text
QMesha — spending governance
  Per-action limit:   $10.00
  Cumulative ceiling: $12.00
  Approval above:      $5.00

  $ 40.00  DENIED     Cost $40.00 exceeds limit $10.00 for action 'tool_call'
  $  7.50  ESCALATED  Requires human approval (threshold: $5.00)
  $  4.50  ALLOWED    Running total $4.50
  $  4.50  ALLOWED    Running total $9.00
  $  4.50  DENIED     Cumulative $13.50 would exceed ceiling $12.00

  Recorded spend: $9.00
```

The last case is the one that matters: three individually-permitted spends, and the third is
stopped because the total would breach the budget. The recorded spend is `$9.00`, not
`$61.50` — refusals consume nothing, so a caller cannot exhaust an allowance with actions
that never ran.

Over MCP the same refusal comes back as a tool execution error rather than a protocol
error, so the model sees it and can reason about it instead of the connection breaking:

```json
{
  "content": [
    {
      "type": "text",
      "text": "{\"status\": \"denied\", \"reason\": \"Cost $42.0000 exceeds limit $10.0000 for action 'commerce'\", \"cost_usd\": 0.0}"
    }
  ],
  "isError": true,
  "resultType": "complete"
}
```

The check runs **before** the downstream call is dispatched, which is the part that
matters: a limit evaluated afterwards is not a limit, because the money is already spent
and any side effect has already happened. The test suite asserts this ordering by
recording whether the downstream server was contacted at all, not merely what was
returned.

## Use it from an MCP client

QMesha ships a stdio MCP server, so any MCP client can use it. Add to your client
configuration (Claude Desktop, Cursor, Windsurf, Zed, or anything else that speaks MCP):

```json
{
  "mcpServers": {
    "qmesha": {
      "command": "uvx",
      "args": ["--from", "qmesha", "qmesha-mcp"],
      "env": {
        "QMESHA_LLM_API_KEY": "sk-...",
        "QMESHA_OBSIDIAN_VAULT_PATH": "~/qmesha-vault",
        "QMESHA_MAX_SPEND_PER_ACTION_USD": "5.00"
      }
    }
  }
}
```

The server implements protocol revision `2026-07-28` — per-request metadata, `resultType`,
`server/discover` — and also answers the legacy `initialize` handshake used by the 2025
revisions, so it works with current clients as well as newer ones.

### Tools exposed

| Tool | Status | What it does |
|---|---|---|
| `find_optimal_mcps` | live | Rank tools across configured MCP servers against a capability description |
| `call_mcp_with_metering` | live | Invoke a downstream MCP tool through the policy engine |
| `create_wiki_page` | live | Write a Markdown note with frontmatter and wiki-links |
| `query_wiki_graph` | live | Search notes and traverse backlinks |
| `deliberate` | live | Convene six role-specialised model calls and return a decision with per-role dissent |
| `create_agent_inbox` | modelled | Agent email — interface only |
| `send_agent_message` | modelled | Agent email — interface only |
| `source_agentic_deals` | modelled | Deal sourcing — interface only |
| `negotiate_terms` | modelled | Negotiation — interface only |
| `create_subscription_intent` | modelled | Subscription billing — interface only |

Tools marked *modelled* return representative data and are not connected to any external
service. They say so in their own description and carry an
`io.qmesha/implementation: "modelled"` annotation, so an agent can filter them out
programmatically. Nothing here silently pretends to work.

## Design principles

Most agent frameworks either lock memory into a proprietary service or leave orchestration,
tool discovery, and spending controls as exercises for the developer. QMesha provides these
as composable, inspectable open-source components:

- **Interoperability over lock-in.** Tools are discovered and invoked through MCP rather
  than hard-coded per provider. The client implements protocol revision `2026-07-28` with
  fallback negotiation for older servers.
- **Portable memory.** Agent knowledge persists as plain Markdown with wikilinks alongside
  vector and graph indices, so the knowledge base stays readable and migratable without
  QMesha.
- **Governance as a first-class layer.** Spending limits and approval flows are enforced
  *before* an agent acts, at a single chokepoint that every spending path routes through.

## Implementation status

This project is under active development, and not every subsystem is complete. The table
below states plainly what is implemented and exercised by tests, what is partial, and what
is still a modelled interface. Modules in the last category carry a warning in their
docstring and return clearly-labelled placeholder values, never silently fabricated ones.

| Subsystem | Status | Notes |
|---|---|---|
| **MCP client** | Implemented | Revision `2026-07-28`, stdio and Streamable HTTP transports, pagination, header annotations, legacy negotiation. Tested against reference servers. |
| **QMesha Council** | Implemented | Six roles, each issuing an independent model call under a constrained schema; concurrent fan-out, quorum and consensus rules. Falls back to a labelled heuristic when no credential is present. |
| **LLM client** | Implemented | Provider-agnostic OpenAI-compatible client; per-family token and reasoning parameter handling, schema-constrained JSON, retries. |
| **Policy engine / HOTL** | Implemented | Per-action limits, cumulative ceilings, approval escalation. Denied spends are not recorded against budgets. |
| **Benchmark harness** | Implemented | Repeated trials, median aggregation, measured noise floor. |
| **AutoResearch loop** | Implemented | Model-generated hypotheses evaluated against real measurements; results reported as recommendations for human review. Deliberately does **not** modify its own source. See [scope](#autoresearch-scope). |
| **Obsidian Wiki memory** | Implemented | Markdown persistence, wikilinks, backlinks, lexical search, vault linting. |
| **LangGraph orchestrator** | Implemented | Goal classification, routing, execution, reflection. |
| **MCP server (stdio)** | Implemented | Protocol revision `2026-07-28` with legacy `initialize` fallback; `server/discover`, paginated `tools/list`, per-tool rate limiting. Verified against QMesha's own client over real pipes. |
| **MCP server (HTTP)** | Implemented | Authenticated FastAPI endpoints; priced calls metered through the policy engine. Not an MCP transport; a REST-shaped API for non-MCP callers. |
| **AgentMail integration** | Partial | Real HTTP paths, exercised only when a key is configured; untested against the live service. Returns results marked `"status": "simulated"` otherwise. |
| **Commerce / metering** | Partial | Metering, budgets, and revenue-share arithmetic are real. The x402 settlement path is not implemented. |
| **Subscriptions** | Partial | Stripe checkout wiring is present; the fallback path returns a placeholder URL. |
| **RentAnAgent** | Modelled interface | Agent pool is a static fixture; no external agent is contacted. |
| **Agentic VC layer** | Modelled interface | Deal sourcing, negotiation, and escrow return illustrative fixtures. |

## Architecture

```
┌──────────────────────────────────────────────────────────────────┐
│                        QMesha Platform                            │
├──────────────────────────────────────────────────────────────────┤
│   CLI (Typer)   │   MCP Server (FastAPI)   │   Orchestrator      │
│                 │   authenticated, metered │   (LangGraph)       │
├─────────────────┴──────────────────────────┴─────────────────────┤
│                                                                   │
│   ┌─────────────────────────┐      ┌──────────────────────────┐  │
│   │   Agent Layer           │      │   MCP Client             │  │
│   │   ─ MetaAgent           │◀────▶│   ─ stdio transport      │  │
│   │   ─ QMeshaCouncil       │      │   ─ Streamable HTTP      │  │
│   │   ─ 6 role prompts      │      │   ─ tool discovery       │  │
│   └───────────┬─────────────┘      └────────────┬─────────────┘  │
│               │                                  │                │
│               ▼                                  ▼                │
│   ┌──────────────────────────────────────────────────────────┐   │
│   │   Policy Engine  (single enforcement chokepoint)          │   │
│   │   per-action limit → cumulative ceiling → HOTL approval   │   │
│   └───────────────────────────┬──────────────────────────────┘   │
│                               │                                   │
│   ┌───────────────────────────▼──────────┐  ┌─────────────────┐  │
│   │   Memory Layer                        │  │  Self-Opt Layer │  │
│   │   ─ Markdown + wikilinks (source of   │  │  ─ Benchmarks   │  │
│   │     truth, portable)                  │  │  ─ Hypotheses   │  │
│   │   ─ Vector index (ChromaDB)           │  │  ─ AutoResearch │  │
│   │   ─ Graph index (NetworkX)            │  └─────────────────┘  │
│   └───────────────────────────────────────┘                       │
└──────────────────────────────────────────────────────────────────┘
```

## Quick start

### Prerequisites

- Python 3.11+
- An OpenAI-compatible API credential for model-backed reasoning (optional; the platform
  runs without one in a clearly-labelled degraded mode)

### Installation

```bash
git clone https://github.com/CHIMERA1B/QMesha.git
cd QMesha
pip install -e ".[dev]"
cp .env.example .env      # then edit .env
```

### Configuration

All settings use the `QMESHA_` prefix and can be supplied by environment variable or
`.env`. The most important ones:

| Variable | Purpose |
|---|---|
| `QMESHA_LLM_API_KEY` | Credential for model-backed reasoning. Without it the council falls back to heuristics and reports itself as degraded. |
| `QMESHA_LLM_BASE_URL` | OpenAI-compatible endpoint. Defaults to the SDK's own default. |
| `QMESHA_LLM_MODEL` | Model used for reasoning. |
| `QMESHA_LLM_COUNCIL_MODEL` | Optional override so deliberation can use a stronger model than routine calls. |
| `QMESHA_MCP_SERVERS` | JSON registry of MCP servers, e.g. `{"time": {"command": ["uvx", "mcp-server-time"]}}`. |
| `QMESHA_MCP_API_KEY` | Shared secret for the server's authenticated endpoints. |
| `QMESHA_MCP_CORS_ALLOW_ORIGINS` | Explicit browser origin allowlist. Empty by default, which disables CORS entirely. |
| `QMESHA_MAX_SPEND_PER_ACTION_USD` | Hard ceiling for any single spending action. |
| `QMESHA_MAX_CUMULATIVE_SPEND_USD` | Ceiling across all actions, so many small spends cannot aggregate past the budget. |
| `QMESHA_REQUIRE_HUMAN_APPROVAL_ABOVE_USD` | Threshold above which an action is escalated for approval instead of executed. Defaults to `$50.00`. |

Run `qmesha status` to see what is configured and what is degraded.

### Running

```bash
qmesha status                            # what is configured, what is degraded
qmesha run "Research AI safety trends"   # process a goal
qmesha council "Expand to the EU?"       # convene a deliberation
qmesha research "Reduce agent latency"   # run an AutoResearch loop
qmesha wiki search "governance"          # search the knowledge graph
qmesha serve --host 127.0.0.1            # start the MCP server
```

### Security note on serving

The MCP server exposes endpoints that spend money and run arbitrary orchestration. It
therefore **fails closed**: unless `QMESHA_MCP_API_KEY` is set, requests are refused with
HTTP 503. For local development only, set `QMESHA_MCP_ALLOW_UNAUTHENTICATED=true`.

CORS is disabled unless you supply an explicit origin allowlist. A wildcard origin is never
used, because combined with credentials it would let any website drive these paid endpoints
on a visitor's behalf.

## AutoResearch scope

The AutoResearch loop runs a hypothesis → experiment → evaluate → learn cycle: a model
proposes concrete optimizations, each candidate is measured against real benchmarks, and
improvements are accepted only when the observed delta exceeds the measured noise floor.

It deliberately **does not modify its own source code**. An agent that edits and commits its
own implementation, gated only by benchmarks it also controls, is a poor safety property
regardless of how well it works. Validated findings are written to the wiki as
recommendations, and a human remains at the commit boundary.

Because significance is judged against measured variance, a run in which nothing genuinely
improved reports zero validated hypotheses rather than manufacturing a result.

## API reference

| Endpoint | Method | Auth | Description |
|---|---|---|---|
| `/health` | GET | none | Health check, for container probes |
| `/tools` | GET | required | List available tools |
| `/tools/{name}` | GET | required | Tool details |
| `/tools/call` | POST | required | Invoke a tool; priced calls are metered |
| `/orchestrate` | POST | required | Submit a goal for orchestration |

```bash
curl -X POST http://localhost:8402/tools/call \
  -H "Content-Type: application/json" \
  -H "X-QMesha-Key: $QMESHA_MCP_API_KEY" \
  -d '{
    "tool_name": "find_optimal_mcps",
    "parameters": {"capability_needed": "image generation"},
    "caller_id": "my-agent",
    "max_cost_usd": 0.01
  }'
```

## Development

```bash
make dev        # install dev dependencies
make test       # run the test suite
make lint       # ruff
make typecheck  # mypy, strict
make check      # all of the above
```

The suite is **348 tests running in under a minute**, with no network access: model
calls are served by a deterministic fake, and credentials are cleared from the environment
so that a machine which happens to have an API key cannot accidentally bill for a test run.

Tests that genuinely exercise a live provider are marked `integration` and deselected by
default. Run them explicitly with a credential present:

```bash
pytest -m integration
```

`mypy --strict` passes across the package with no ignores for first-party code.

## Project structure

```
qmesha/
├── config.py                 # Pydantic settings
├── llm.py                    # Provider-agnostic LLM client
├── mcp_client.py             # MCP client: stdio + Streamable HTTP
├── orchestrator.py           # LangGraph orchestration pipeline
├── policy_engine.py          # HOTL governance chokepoint
├── tracing.py                # Optional LangSmith instrumentation
├── cli.py                    # Typer CLI
├── agents/meta_agent.py      # MetaAgent + QMeshaCouncil
├── tools/                    # Wiki, MCP market, commerce, mail, subscriptions
├── memory/                   # Hybrid Markdown + vector + graph memory
├── self_opt/
│   ├── benchmarks.py         # Measurement harness
│   └── autoresearch_loop.py  # Hypothesis → experiment → evaluate
├── vc_layer/                 # Modelled VC interfaces
└── mcp_servers/              # FastAPI MCP server
```

## Contributing

Contributions are welcome. Please read [CONTRIBUTING.md](CONTRIBUTING.md) for development
setup, coding standards, and the pull request process, and
[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) for community expectations. Security issues should
be reported per [SECURITY.md](SECURITY.md).

Project direction and decision-making are documented in [GOVERNANCE.md](GOVERNANCE.md), and
planned work, open questions, and explicit non-goals are tracked in [ROADMAP.md](ROADMAP.md).

Good first contributions include implementing one of the subsystems marked *modelled
interface* above, or extending MCP transport coverage.

## License

Apache License 2.0 — see [LICENSE](LICENSE).

Apache-2.0 was chosen over other permissive licenses for its explicit patent grant, which
gives downstream adopters and their legal teams clearer assurances when building on QMesha.
