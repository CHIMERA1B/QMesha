---
title: Revenue Share Model
created: 2025-01-16T09:00:00Z
tags:
  - commerce
  - economics
  - tokenomics
source: internal
---

# Revenue Share Model

QMesha implements a transparent revenue share model for all tool invocations and agent-to-agent commerce.

## Split Structure

| Recipient | Share | Role |
|-----------|-------|------|
| Tool Creator | 70% | Built and maintains the tool |
| Platform (QMesha) | 15% | Infrastructure and orchestration |
| Referrer | 10% | Discovery and recommendation |
| Treasury | 5% | Protocol development fund |

## Metering

Every tool invocation is metered via the [[MCP Tool Marketplace]]:
- **Unit cost** — Set by the tool creator per invocation
- **Usage tracking** — Accumulated per-user, per-tool
- **Budget enforcement** — Checked against user's allocated budget before execution

## x402 Protocol Integration

The x402 protocol enables:
- Machine-to-machine micropayments
- Cryptographic proof of service delivery
- Automatic settlement without intermediaries

## Related

- [[MCP Tool Marketplace]]
- [[HOTL Policy Engine]]
- [[QMesha Architecture]]
