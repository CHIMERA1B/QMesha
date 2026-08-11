"""Tests for QMesha Agentic VC Layer."""

import pytest

from qmesha.vc_layer.agentic_vc_tools import (
    create_escrow,
    evaluate_deal,
    negotiate_terms,
    release_escrow,
    source_deals,
)


class TestDealSourcing:
    """Test deal sourcing."""

    @pytest.mark.asyncio
    async def test_source_deals_returns_results(self):
        deals = await source_deals(criteria="AI startups with MRR")
        assert isinstance(deals, list)
        assert len(deals) > 0
        assert "deal_id" in deals[0]
        assert "name" in deals[0]

    @pytest.mark.asyncio
    async def test_source_deals_with_sector_filter(self):
        deals = await source_deals(criteria="tech", sectors=["AI/ML"])
        for deal in deals:
            assert deal["sector"] == "AI/ML"


class TestDealEvaluation:
    """Test deal evaluation."""

    @pytest.mark.asyncio
    async def test_evaluate_sourced_deal(self):
        deals = await source_deals(criteria="test")
        assert len(deals) > 0

        result = await evaluate_deal(deal_id=deals[0]["deal_id"])
        assert "total_score" in result
        assert "recommendation" in result
        assert result["recommendation"] in ("strong_invest", "invest", "watchlist", "pass")
        assert "scores" in result

    @pytest.mark.asyncio
    async def test_evaluate_nonexistent_deal(self):
        result = await evaluate_deal(deal_id="nonexistent-id")
        assert result["status"] == "error"


class TestNegotiation:
    """Test term negotiation."""

    @pytest.mark.asyncio
    async def test_negotiate_acceptable_terms(self):
        deals = await source_deals(criteria="test")
        deal = deals[0]

        result = await negotiate_terms(
            deal_id=deal["deal_id"],
            proposed_terms={
                "investment_usd": deal["ask_amount_usd"],
                "valuation_usd": deal["valuation_usd"],  # Full ask
            },
        )
        assert result["status"] in ("accepted", "counter_offer")

    @pytest.mark.asyncio
    async def test_negotiate_low_valuation(self):
        deals = await source_deals(criteria="test")
        deal = deals[0]

        result = await negotiate_terms(
            deal_id=deal["deal_id"],
            proposed_terms={
                "valuation_usd": deal["valuation_usd"] * 0.5,  # 50% of ask
            },
        )
        assert result["status"] == "counter_offer"
        assert "counter_terms" in result


class TestEscrow:
    """Test escrow operations."""

    @pytest.mark.asyncio
    async def test_create_escrow(self):
        deals = await source_deals(criteria="test")
        deal = deals[0]

        result = await create_escrow(
            deal_id=deal["deal_id"],
            amount_usd=1000.0,
            conditions=["Due diligence complete"],
        )
        assert result["status"] == "locked"
        assert result["amount_usd"] == 1000.0
        assert "escrow_id" in result

    @pytest.mark.asyncio
    async def test_release_escrow_conditions_met(self):
        deals = await source_deals(criteria="test")
        escrow = await create_escrow(
            deal_id=deals[0]["deal_id"],
            amount_usd=500.0,
            conditions=["Condition A", "Condition B"],
        )

        result = await release_escrow(
            escrow_id=escrow["escrow_id"],
            conditions_met=["Condition A", "Condition B"],
        )
        assert result["status"] == "released"

    @pytest.mark.asyncio
    async def test_release_escrow_conditions_not_met(self):
        deals = await source_deals(criteria="test")
        escrow = await create_escrow(
            deal_id=deals[0]["deal_id"],
            amount_usd=500.0,
            conditions=["Condition A", "Condition B"],
        )

        result = await release_escrow(
            escrow_id=escrow["escrow_id"],
            conditions_met=["Condition A"],  # Missing B
        )
        assert result["status"] == "conditions_not_met"
        assert "Condition B" in result["unmet_conditions"]
