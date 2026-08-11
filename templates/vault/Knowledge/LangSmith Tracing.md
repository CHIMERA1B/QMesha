---
title: LangSmith Tracing
created: 2025-01-17T10:00:00Z
tags:
  - observability
  - tracing
  - optimization
source: internal
---

# LangSmith Tracing

QMesha integrates LangSmith for full observability across all LLM calls, agent orchestration steps, and tool invocations.

## What Gets Traced

- Every LangGraph node execution (classify, memory, policy, execute, log)
- LLM calls with full prompt/response pairs
- Tool invocations with input/output and latency
- Council deliberation rounds and vote distributions
- AutoResearch iterations with hypothesis/result pairs

## Feedback Loop

Traces feed into TensorZero for:
- **Model routing** — Automatically select the best model per task type
- **Prompt optimization** — A/B test prompt variants based on outcome quality
- **Cost optimization** — Balance quality vs. cost across model tiers

## Key Metrics

| Metric | Type | Description |
|--------|------|-------------|
| `goal_quality` | float (0-1) | Overall goal completion quality |
| `council_consensus` | float (0-1) | Strength of council agreement |
| `research_confidence` | float (0-1) | Confidence in research findings |
| `deal_score` | float (0-1) | VC deal evaluation accuracy |
| `tool_latency_ms` | int | Tool invocation response time |

## Related

- [[AutoResearch Loop]]
- [[Orchestrator]]
- [[QMesha Architecture]]
