---
title: QMesha Architecture
created: 2025-01-15T10:00:00Z
tags:
  - architecture
  - core
  - system-design
source: internal
---

# QMesha Architecture

QMesha is an **agentic AI platform** built on the OODA loop (Observe → Orient → Decide → Act) with multi-agent orchestration, self-optimization, and human-on-the-loop governance.

## Core Components

### [[Orchestrator]]

The central LangGraph-based pipeline that processes goals through:
1. **Classification** — Categorize incoming goals (research, commerce, VC, council, tool discovery, self-improvement, general)
2. **Memory Consultation** — Query the [[Obsidian Wiki]] knowledge graph for relevant context
3. **Policy Check** — Evaluate against [[HOTL Policy Engine]] spending limits and approval thresholds
4. **Execution** — Route to the appropriate agent or tool
5. **Wiki Logging** — Persist results back to the knowledge graph

### [[QMesha Council]]

A 6-role deliberation system for complex decisions:
- **Strategist** — Long-term vision and positioning
- **Risk Analyst** — Threat identification and mitigation
- **Market Researcher** — Competitive landscape and trends
- **Technical Evaluator** — Feasibility and implementation quality
- **Ethics Reviewer** — Alignment, fairness, and compliance
- **Financial Analyst** — ROI, cost structures, and financial viability

### [[MCP Tool Marketplace]]

Dynamic tool discovery via the x402 protocol:
- Browse and invoke MCP-compatible tools
- Per-call cost metering with budget enforcement
- Revenue share: 70% creator / 15% platform / 10% referrer / 5% treasury

### [[Agentic VC Pipeline]]

Full venture capital workflow:
- Deal sourcing with AI-powered evaluation
- Kanban stages: Sourced → Evaluating → Negotiating → Term Sheet → In Escrow → Funded
- Automated due diligence scoring

## Related

- [[AutoResearch Loop]]
- [[Revenue Share Model]]
- [[HOTL Policy Engine]]
