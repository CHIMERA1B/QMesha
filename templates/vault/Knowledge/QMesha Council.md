---
title: QMesha Council
created: 2025-01-16T11:00:00Z
tags:
  - council
  - deliberation
  - governance
source: internal
---

# QMesha Council

The QMesha Council is a multi-agent deliberation system that convenes 6 specialized roles to evaluate complex decisions through structured debate and consensus voting.

## Roles

### Strategist
- **Focus:** Long-term positioning, competitive advantage, vision alignment
- **Voting weight:** Equal (1.0)

### Risk Analyst
- **Focus:** Threat identification, downside scenarios, mitigation strategies
- **Voting weight:** Equal (1.0)

### Market Researcher
- **Focus:** Competitive landscape, market trends, timing analysis
- **Voting weight:** Equal (1.0)

### Technical Evaluator
- **Focus:** Feasibility, implementation quality, scalability, tech debt
- **Voting weight:** Equal (1.0)

### Ethics Reviewer
- **Focus:** Alignment, fairness, compliance, societal impact
- **Voting weight:** Equal (1.0)

### Financial Analyst
- **Focus:** ROI projections, cost structures, financial viability, unit economics
- **Voting weight:** Equal (1.0)

## Deliberation Process

1. **Topic Presentation** — The question or proposal is presented to all roles
2. **Independent Analysis** — Each role evaluates from their perspective
3. **Vote Casting** — Each role votes approve/reject with confidence score (0-1)
4. **Consensus Calculation** — Weighted average determines outcome
5. **Decision Recording** — Result logged to [[Obsidian Wiki]] under `Councils/`

## Consensus Threshold

- **≥ 0.7** — Strong consensus, auto-approve
- **0.5 – 0.7** — Weak consensus, flag for human review
- **< 0.5** — No consensus, deny or escalate

## Related

- [[QMesha Architecture]]
- [[HOTL Policy Engine]]
- [[Orchestrator]]
