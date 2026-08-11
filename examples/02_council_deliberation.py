#!/usr/bin/env python3
"""
Council deliberation.

Seats the six council roles on a proposal and prints how each voted.

Every role issues an independent model call, so a full council costs six calls. Without
`QMESHA_LLM_API_KEY` the council still runs, but falls back to keyword heuristics and marks
the result `degraded`. That path is worth seeing too: it shows the platform reporting reduced
capability rather than presenting a heuristic as deliberation.

Usage:
    python examples/02_council_deliberation.py
    python examples/02_council_deliberation.py "Should we adopt a plugin architecture?"
"""

from __future__ import annotations

import asyncio
import sys

from qmesha.agents.meta_agent import AgentRole, QMeshaCouncil

# A proposal with a defensible objection available to several roles, so that the votes
# differ from one another instead of all restating the same point.
DEFAULT_TOPIC = (
    "Allow autonomous agents to spend up to $10,000 per transaction "
    "without human approval, to reduce operator friction."
)


async def main() -> None:
    topic = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_TOPIC

    print("QMesha — council deliberation")
    print(f"\nProposal: {topic}\n")

    council = QMeshaCouncil(roles=list(AgentRole))
    print(
        f"Seated {len(council.agents)} roles. "
        f"Quorum {council.quorum:.0%}, consensus threshold "
        f"{council.consensus_threshold:.0%}.\n"
    )

    result = await council.deliberate(topic=topic)

    for vote in result.get("votes", []):
        role = str(vote.get("role", "unknown"))
        decision = str(vote.get("decision", "unknown"))
        confidence = float(vote.get("confidence", 0.0))
        method = str(vote.get("evaluation_method", "unknown"))
        print(f"  {role:<20} {decision:<9} confidence {confidence:.2f}  [{method}]")
        reasoning = (vote.get("reasoning") or "").strip()
        if reasoning:
            print(f"      {reasoning[:160]}")

    print(f"\nOutcome: {str(result.get('outcome', 'unknown')).upper()}")
    print(f"Consensus score: {float(result.get('consensus_score', 0.0)):.2%}")

    if result.get("degraded"):
        print(
            "\nThis decision is DEGRADED: at least one vote came from the heuristic "
            "fallback rather than a model. Set QMESHA_LLM_API_KEY for genuine "
            "deliberation."
        )

    summary = (result.get("reasoning_summary") or "").strip()
    if summary:
        print(f"\nSummary: {summary}")


if __name__ == "__main__":
    asyncio.run(main())
