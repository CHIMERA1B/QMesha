---
title: Orchestrator
created: 2025-01-15T10:30:00Z
tags:
  - core
  - orchestration
  - langgraph
source: internal
---

# Orchestrator

The QMesha Orchestrator is the central nervous system of the platform. It implements the **OODA loop** using a LangGraph state machine.

## Goal Categories

| Category | Trigger Keywords | Execution Path |
|----------|-----------------|----------------|
| Research | research, analyze, investigate | [[AutoResearch Loop]] |
| Commerce | buy, sell, pay, subscribe | x402 + metered billing |
| Deal Sourcing | source deals, invest, VC | [[Agentic VC Pipeline]] |
| Council | deliberate, vote, decide | [[QMesha Council]] |
| Tool Discovery | find tool, MCP, marketplace | [[MCP Tool Marketplace]] |
| Self-Improvement | improve, optimize, upgrade | AutoResearch (self-targeted) |
| General | anything else | rent_agent pattern |

## State Flow

```
classify_goal → consult_memory → check_policy → [route] → execute_* → log_to_wiki → END
```

## Configuration

Key settings in `qmesha/config.py`:
- `max_spend_per_action_usd` — Maximum cost before HOTL approval required
- `hotl_approval_threshold_usd` — Spending threshold triggering human review
- `autoresearch_max_iterations` — Cap on research loop depth

## Related

- [[QMesha Architecture]]
- [[HOTL Policy Engine]]
- [[LangSmith Tracing]]
