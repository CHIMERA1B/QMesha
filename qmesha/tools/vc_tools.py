"""
VC Tools — Agentic Venture Capital layer.

Provides deal sourcing, evaluation, negotiation, and escrow
capabilities for the QMesha agentic VC system.
"""

from __future__ import annotations

from typing import Any

import structlog

logger = structlog.get_logger(__name__)


async def source_deals(
    criteria: str,
    max_results: int = 10,
    sectors: list[str] | None = None,
) -> list[dict[str, Any]]:
    """
    Source investment deals matching criteria.

    Args:
        criteria: Natural language investment criteria.
        max_results: Maximum deals to return.
        sectors: Optional sector filters.

    Returns:
        List of deal opportunities.
    """
    from qmesha.vc_layer.agentic_vc_tools import source_deals as _source

    return await _source(criteria=criteria, max_results=max_results, sectors=sectors)


async def evaluate_deal(
    deal_id: str,
    evaluation_criteria: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Evaluate a specific deal opportunity.

    Args:
        deal_id: The deal identifier to evaluate.
        evaluation_criteria: Optional custom evaluation criteria.

    Returns:
        Evaluation result with scores and recommendation.
    """
    from qmesha.vc_layer.agentic_vc_tools import evaluate_deal as _evaluate

    return await _evaluate(deal_id=deal_id, criteria=evaluation_criteria)
