"""
Agentic VC Tools — Deal sourcing, evaluation, negotiation, and escrow.

.. warning::

   **Roadmap component, not production capability.** Deals come from static
   fixtures rather than any real sourcing channel, scoring uses fixed heuristics
   rather than model reasoning, and escrow is an in-memory record that moves no
   money. The module demonstrates the intended workflow shape; treat every figure
   it returns as illustrative. See the feature status table in the README.

Workflow modelled here:
- Deal sourcing from multiple channels
- Multi-dimensional evaluation scoring
- Term negotiation with counter-offer logic
- In-memory escrow standing in for investment execution
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

import structlog

from qmesha.config import settings

logger = structlog.get_logger(__name__)


# ═══════════════════════════════════════════════════════════════
# Models
# ═══════════════════════════════════════════════════════════════


class DealStage(StrEnum):
    SOURCED = "sourced"
    EVALUATING = "evaluating"
    NEGOTIATING = "negotiating"
    TERM_SHEET = "term_sheet"
    IN_ESCROW = "in_escrow"
    FUNDED = "funded"
    REJECTED = "rejected"


class EscrowStatus(StrEnum):
    PENDING = "pending"
    LOCKED = "locked"
    RELEASED = "released"
    REFUNDED = "refunded"


@dataclass
class Deal:
    """A venture deal opportunity."""

    deal_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    name: str = ""
    description: str = ""
    sector: str = ""
    stage: DealStage = DealStage.SOURCED
    valuation_usd: float = 0.0
    ask_amount_usd: float = 0.0
    equity_offered_pct: float = 0.0
    founder_info: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)
    evaluation_score: float = 0.0
    source: str = ""
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {
            "deal_id": self.deal_id,
            "name": self.name,
            "description": self.description,
            "sector": self.sector,
            "stage": self.stage.value,
            "valuation_usd": self.valuation_usd,
            "ask_amount_usd": self.ask_amount_usd,
            "equity_offered_pct": self.equity_offered_pct,
            "evaluation_score": self.evaluation_score,
            "source": self.source,
            "created_at": self.created_at,
        }


@dataclass
class EscrowAccount:
    """Simulated escrow for deal execution."""

    escrow_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    deal_id: str = ""
    amount_usd: float = 0.0
    status: EscrowStatus = EscrowStatus.PENDING
    depositor: str = ""
    recipient: str = ""
    conditions: list[str] = field(default_factory=list)
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    expires_at: str = field(
        default_factory=lambda: (datetime.now(UTC) + timedelta(days=30)).isoformat()
    )


# In-memory stores
_deals: dict[str, Deal] = {}
_escrows: dict[str, EscrowAccount] = {}


# ═══════════════════════════════════════════════════════════════
# Deal Sourcing
# ═══════════════════════════════════════════════════════════════


async def source_deals(
    criteria: str,
    max_results: int = 10,
    sectors: list[str] | None = None,
    min_valuation_usd: float = 0,
    max_valuation_usd: float = float("inf"),
) -> list[dict[str, Any]]:
    """
    Source investment deals from multiple channels.

    Searches across:
    - TrustMRR marketplace
    - Agentic.market agent listings
    - Internal deal pipeline
    - Obsidian Wiki deal notes

    Args:
        criteria: Natural language investment criteria.
        max_results: Maximum deals to return.
        sectors: Optional sector filters.
        min_valuation_usd: Minimum valuation filter.
        max_valuation_usd: Maximum valuation filter.

    Returns:
        List of deal opportunity dicts.
    """
    logger.info("deal_sourcing_started", criteria=criteria[:100])

    # Static fixtures, not a real sourcing channel. See the roadmap note in the
    # helper's docstring and the feature status table in the README.
    raw_deals = _generate_sample_deals(sectors)

    # Filter by valuation
    filtered = [d for d in raw_deals if min_valuation_usd <= d.valuation_usd <= max_valuation_usd]

    # Store and return
    for deal in filtered[:max_results]:
        _deals[deal.deal_id] = deal

    results = [d.to_dict() for d in filtered[:max_results]]
    logger.info("deals_sourced", count=len(results))
    return results


# ═══════════════════════════════════════════════════════════════
# Deal Evaluation
# ═══════════════════════════════════════════════════════════════


async def evaluate_deal(
    deal_id: str,
    criteria: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Perform multi-dimensional evaluation of a deal.

    Scoring dimensions:
    - Market opportunity (0-10)
    - Team quality (0-10)
    - Product/tech (0-10)
    - Financials (0-10)
    - Risk assessment (0-10, inverted)

    Args:
        deal_id: The deal to evaluate.
        criteria: Optional custom evaluation weights.

    Returns:
        Evaluation result with dimensional scores and recommendation.
    """
    deal = _deals.get(deal_id)
    if not deal:
        return {"status": "error", "error": f"Deal not found: {deal_id}"}

    deal.stage = DealStage.EVALUATING

    # Multi-dimensional scoring
    scores = {
        "market_opportunity": _score_market(deal),
        "team_quality": _score_team(deal),
        "product_tech": _score_product(deal),
        "financials": _score_financials(deal),
        "risk_assessment": _score_risk(deal),
    }

    # Weighted average
    weights = criteria or {
        "market_opportunity": 0.25,
        "team_quality": 0.25,
        "product_tech": 0.20,
        "financials": 0.20,
        "risk_assessment": 0.10,
    }

    total_score = sum(scores[dim] * weights.get(dim, 0.2) for dim in scores)
    deal.evaluation_score = round(total_score, 2)

    # Recommendation
    if total_score >= 7.5:
        recommendation = "strong_invest"
    elif total_score >= 6.0:
        recommendation = "invest"
    elif total_score >= 4.5:
        recommendation = "watchlist"
    else:
        recommendation = "pass"

    logger.info(
        "deal_evaluated",
        deal_id=deal_id,
        score=total_score,
        recommendation=recommendation,
    )

    return {
        "deal_id": deal_id,
        "deal_name": deal.name,
        "scores": scores,
        "total_score": total_score,
        "recommendation": recommendation,
        "stage": deal.stage.value,
    }


# ═══════════════════════════════════════════════════════════════
# Negotiation
# ═══════════════════════════════════════════════════════════════


async def negotiate_terms(
    deal_id: str,
    proposed_terms: dict[str, Any],
) -> dict[str, Any]:
    """
    Negotiate investment terms for a deal.

    Args:
        deal_id: The deal to negotiate.
        proposed_terms: Proposed investment terms.

    Returns:
        Negotiation result with counter-offer or acceptance.
    """
    deal = _deals.get(deal_id)
    if not deal:
        return {"status": "error", "error": f"Deal not found: {deal_id}"}

    deal.stage = DealStage.NEGOTIATING

    proposed_amount = proposed_terms.get("investment_usd", deal.ask_amount_usd)
    proposed_equity = proposed_terms.get("equity_pct", deal.equity_offered_pct)
    proposed_valuation = proposed_terms.get("valuation_usd", deal.valuation_usd)

    # Simple negotiation logic
    if proposed_valuation >= deal.valuation_usd * 0.9:
        # Accept if within 10% of ask
        deal.stage = DealStage.TERM_SHEET
        return {
            "deal_id": deal_id,
            "status": "accepted",
            "final_terms": {
                "investment_usd": proposed_amount,
                "equity_pct": proposed_equity,
                "valuation_usd": proposed_valuation,
            },
            "stage": deal.stage.value,
        }
    # Counter-offer
    counter_valuation = deal.valuation_usd * 0.95
    counter_equity = deal.equity_offered_pct * 1.1
    return {
        "deal_id": deal_id,
        "status": "counter_offer",
        "counter_terms": {
            "investment_usd": proposed_amount,
            "equity_pct": min(counter_equity, 30.0),
            "valuation_usd": counter_valuation,
        },
        "message": "Counter-offer: slightly reduced valuation with increased equity.",
        "stage": deal.stage.value,
    }


# ═══════════════════════════════════════════════════════════════
# Escrow
# ═══════════════════════════════════════════════════════════════


async def create_escrow(
    deal_id: str,
    amount_usd: float,
    depositor: str = "qmesha-vc",
    conditions: list[str] | None = None,
) -> dict[str, Any]:
    """
    Create an escrow account for a deal.

    Args:
        deal_id: The deal this escrow is for.
        amount_usd: Amount to escrow.
        depositor: The depositing party.
        conditions: Release conditions.

    Returns:
        Escrow account details.
    """
    if not settings.vc_escrow_enabled:
        return {"status": "error", "error": "Escrow is disabled in configuration."}

    if amount_usd > settings.vc_max_investment_usd:
        return {
            "status": "error",
            "error": (
                f"Amount ${amount_usd} exceeds max investment ${settings.vc_max_investment_usd}"
            ),
        }

    deal = _deals.get(deal_id)
    if deal:
        deal.stage = DealStage.IN_ESCROW

    escrow = EscrowAccount(
        deal_id=deal_id,
        amount_usd=amount_usd,
        status=EscrowStatus.LOCKED,
        depositor=depositor,
        recipient=deal.founder_info.get("name", "unknown") if deal else "unknown",
        conditions=conditions or ["Due diligence complete", "Legal review passed"],
    )
    _escrows[escrow.escrow_id] = escrow

    logger.info("escrow_created", escrow_id=escrow.escrow_id, amount=amount_usd)

    return {
        "escrow_id": escrow.escrow_id,
        "deal_id": deal_id,
        "amount_usd": amount_usd,
        "status": escrow.status.value,
        "conditions": escrow.conditions,
        "expires_at": escrow.expires_at,
    }


async def release_escrow(
    escrow_id: str,
    conditions_met: list[str] | None = None,
) -> dict[str, Any]:
    """
    Release escrow funds when conditions are met.

    Args:
        escrow_id: The escrow to release.
        conditions_met: List of conditions that have been satisfied.

    Returns:
        Release confirmation.
    """
    escrow = _escrows.get(escrow_id)
    if not escrow:
        return {"status": "error", "error": f"Escrow not found: {escrow_id}"}

    if escrow.status != EscrowStatus.LOCKED:
        return {"status": "error", "error": f"Escrow is {escrow.status.value}, cannot release."}

    # Check if all conditions are met
    met = set(conditions_met or [])
    required = set(escrow.conditions)
    unmet = required - met

    if unmet:
        return {
            "escrow_id": escrow_id,
            "status": "conditions_not_met",
            "unmet_conditions": list(unmet),
        }

    escrow.status = EscrowStatus.RELEASED
    deal = _deals.get(escrow.deal_id)
    if deal:
        deal.stage = DealStage.FUNDED

    logger.info("escrow_released", escrow_id=escrow_id, amount=escrow.amount_usd)

    return {
        "escrow_id": escrow_id,
        "status": "released",
        "amount_usd": escrow.amount_usd,
        "recipient": escrow.recipient,
        "deal_stage": "funded",
    }


# ═══════════════════════════════════════════════════════════════
# Helpers
# ═══════════════════════════════════════════════════════════════


def _generate_sample_deals(sectors: list[str] | None) -> list[Deal]:
    """
    Return a fixed set of illustrative deals.

    These are static fixtures for demonstrating the pipeline, not results from any
    real sourcing channel. The VC layer is documented as a roadmap component for
    exactly this reason; see the feature status table in the README.
    """
    sample_deals = [
        Deal(
            name="AgentFlow AI",
            description="AI-powered workflow automation for enterprise",
            sector="AI/ML",
            valuation_usd=5_000_000,
            ask_amount_usd=500_000,
            equity_offered_pct=10.0,
            founder_info={"name": "Agent Corp", "track_record": "2 exits"},
            metrics={"mrr": 50000, "growth_rate": 0.15, "churn": 0.03},
            source="agentic.market",
        ),
        Deal(
            name="DataMesh Protocol",
            description="Decentralized data marketplace for AI training",
            sector="Data/Web3",
            valuation_usd=8_000_000,
            ask_amount_usd=1_000_000,
            equity_offered_pct=12.5,
            founder_info={"name": "Mesh Labs", "track_record": "1 exit"},
            metrics={"mrr": 80000, "growth_rate": 0.20, "churn": 0.05},
            source="trustmrr",
        ),
        Deal(
            name="ToolChain MCP",
            description="Universal MCP tool aggregation and routing",
            sector="Developer Tools",
            valuation_usd=3_000_000,
            ask_amount_usd=300_000,
            equity_offered_pct=10.0,
            founder_info={"name": "ToolChain Inc", "track_record": "new"},
            metrics={"mrr": 20000, "growth_rate": 0.30, "churn": 0.02},
            source="internal_pipeline",
        ),
    ]

    if sectors:
        sample_deals = [d for d in sample_deals if d.sector in sectors]

    return sample_deals


def _score_market(deal: Deal) -> float:
    """Score market opportunity (0-10)."""
    mrr = float(deal.metrics.get("mrr", 0) or 0)
    growth = float(deal.metrics.get("growth_rate", 0) or 0)
    return min(10.0, (mrr / 10000) + (growth * 20))


def _score_team(deal: Deal) -> float:
    """Score team quality (0-10)."""
    track_record = deal.founder_info.get("track_record", "")
    if "exit" in track_record:
        return 8.0
    return 5.0


def _score_product(deal: Deal) -> float:
    """Score product/tech (0-10)."""
    if deal.metrics.get("mrr", 0) > 0:
        return 7.0  # Has revenue = product works
    return 4.0


def _score_financials(deal: Deal) -> float:
    """Score financials (0-10)."""
    churn = deal.metrics.get("churn", 0.1)
    mrr = deal.metrics.get("mrr", 0)
    if churn < 0.03 and mrr > 50000:
        return 9.0
    if churn < 0.05:
        return 7.0
    return 5.0


def _score_risk(deal: Deal) -> float:
    """Score risk (0-10, higher = less risky)."""
    if deal.valuation_usd > 10_000_000:
        return 4.0  # High valuation = more risk
    if deal.metrics.get("mrr", 0) > 0:
        return 7.0
    return 5.0
