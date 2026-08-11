# QMesha platform — MCP integration reference

How an external agent connects to a running QMesha server and what it can call. Every tool
name, price, and parameter below is taken from the server's registry in
`qmesha/mcp_servers/qmesha_platform_server.py`.

A previous version of this document described roughly nineteen tools with names that were
never registered, alongside environment variables the code does not read. It has been
rewritten against the implementation. Before relying on any entry here, check the
[implementation status table](README.md#implementation-status) — several tools are
deliberately shipped as modelled interfaces and say so.

## Connection

| Field | Value |
|---|---|
| Transport | HTTP, FastAPI, default port `8402` |
| Authentication | `X-QMesha-Key` request header |
| Credential setting | `QMESHA_MCP_API_KEY` |
| Health probe | `GET /health`, unauthenticated |

The server **fails closed**. If `QMESHA_MCP_API_KEY` is unset it refuses requests with HTTP
503 rather than serving them anonymously, because these endpoints spend money and run
arbitrary orchestration. Set `QMESHA_MCP_ALLOW_UNAUTHENTICATED=true` for local development
only.

Note this is a plain header, not an OAuth bearer token, and the comparison is constant-time.

## Endpoints

| Endpoint | Method | Auth | Purpose |
|---|---|---|---|
| `/health` | GET | no | Liveness, for container probes |
| `/tools` | GET | yes | Registry of available tools |
| `/tools/{name}` | GET | yes | One tool's definition |
| `/tools/call` | POST | yes | Invoke a tool; priced calls are metered |
| `/orchestrate` | POST | yes | Submit a goal to the orchestrator |

## Registered tools

Ten tools are registered. Prices are per call, in USD, and are charged through the same
policy engine that governs internal spending: an external caller is subject to the same
per-action and cumulative limits, and a call that would breach them is refused rather than
executed and billed.

| Tool | Category | Price | Description |
|---|---|---|---|
| `find_optimal_mcps` | discovery | $0.001 | Search across MCP marketplaces for tools matching a capability need |
| `call_mcp_with_metering` | execution | $0.010 | Invoke an MCP tool with metering |
| `create_agent_inbox` | communication | $0.000 | Create an AgentMail inbox |
| `send_agent_message` | communication | $0.000 | Send a message between agents |
| `create_wiki_page` | memory | $0.000 | Create a page in the knowledge graph |
| `query_wiki_graph` | memory | $0.001 | Search the knowledge graph |
| `source_agentic_deals` | vc | $0.010 | Source deals from the VC pipeline |
| `negotiate_terms` | vc | $0.010 | Negotiate investment terms |
| `create_subscription_intent` | billing | $0.000 | Create a platform subscription |
| `deliberate` | governance | $0.050 | Convene the council on a topic |

`deliberate` is the most expensive because it issues one model call per seated role. The
price reflects real cost rather than an arbitrary tariff.

Call `GET /tools` on a running server for authoritative JSON Schema parameters, since the
registry is the source of truth and this table is a summary of it.

## Invoking a tool

```bash
curl -X POST http://localhost:8402/tools/call \
  -H "Content-Type: application/json" \
  -H "X-QMesha-Key: $QMESHA_MCP_API_KEY" \
  -d '{
    "tool_name": "query_wiki_graph",
    "parameters": {"query": "governance", "max_results": 5},
    "caller_id": "my-agent",
    "max_cost_usd": 0.01
  }'
```

`caller_id` identifies the spending principal, so budgets are tracked per caller.
`max_cost_usd` is the caller's own ceiling, applied in addition to the server's limits;
whichever is lower governs.

A response reports `status`, `result`, `cost_usd`, and `error`. A refusal on governance
grounds is reported as an error with the reason, and no cost is recorded.

## Submitting a goal

```bash
curl -X POST http://localhost:8402/orchestrate \
  -H "Content-Type: application/json" \
  -H "X-QMesha-Key: $QMESHA_MCP_API_KEY" \
  -d '{"goal": "Summarise what the wiki says about governance"}'
```

The orchestrator classifies the goal into one of `research`, `commerce`, `deal_sourcing`,
`council`, `tool_discovery`, `self_improvement`, or `general`, routes it accordingly, and
returns the outcome with a cost figure and any errors.

## Interpreting a degraded response

When no model credential is configured, reasoning falls back to keyword heuristics. Affected
responses set `degraded: true`, cap confidence, and state in their reasoning that no
substantive review took place.

Treat a degraded decision as unreviewed. The flag exists so that a caller is never handed a
heuristic dressed up as deliberation.

## Configuration

All settings use the `QMESHA_` prefix. The full annotated list is in
[`.env.example`](.env.example); `qmesha status` prints what is configured and what is
degraded. The ones an integrator most needs:

```bash
QMESHA_MCP_API_KEY=...                  # required to serve
QMESHA_LLM_API_KEY=...                  # else reasoning is degraded
QMESHA_MCP_CORS_ALLOW_ORIGINS=          # empty disables cross-origin browser access
QMESHA_MAX_SPEND_PER_ACTION_USD=5.0
QMESHA_MAX_CUMULATIVE_SPEND_USD=100.0
QMESHA_REQUIRE_HUMAN_APPROVAL_ABOVE_USD=50.0
```

Tracing is optional and, unlike the above, is read directly by the LangSmith SDK rather than
through QMesha's settings: `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT`.
