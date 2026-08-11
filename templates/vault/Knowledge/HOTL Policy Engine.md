---
title: HOTL Policy Engine
created: 2025-01-15T11:00:00Z
tags:
  - governance
  - policy
  - safety
source: internal
---

# HOTL Policy Engine

**Human-On-The-Loop (HOTL)** governance ensures that autonomous agent actions remain within approved boundaries while preserving operational speed.

## Design Principles

1. **Speed by default** — Most actions execute immediately without human intervention
2. **Escalation by exception** — Only high-risk or high-cost actions require approval
3. **Audit trail** — Every policy decision is logged for post-hoc review
4. **Configurable thresholds** — Operators can tune sensitivity per-domain

## Policy Rules

### Spending Limits

| Threshold | Action |
|-----------|--------|
| < $1.00 | Auto-approve, log only |
| $1.00 – $50.00 | Auto-approve, notify owner |
| $50.00 – $500.00 | Require explicit approval |
| > $500.00 | Deny, escalate to council |

### Category-Specific Rules

- **VC Deals** — Any deal entering "In Escrow" stage triggers owner notification
- **Self-Improvement** — Code modifications require approval above confidence threshold
- **Commerce** — Recurring subscriptions require one-time approval

## Integration

The [[Orchestrator]] calls `PolicyEngine.evaluate()` before every execution node. If denied, the goal is halted and logged to the [[Obsidian Wiki]] with reason.

## Related

- [[QMesha Architecture]]
- [[Orchestrator]]
- [[Revenue Share Model]]
