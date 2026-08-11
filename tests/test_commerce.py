"""
Tests for QMesha commerce tools.

Beyond arithmetic, these cover the property that gives the human-on-the-loop
design its meaning: metered spending is refused when policy says no, and a
refused spend leaves no trace in the ledger. An earlier version of this module
logged a warning and spent the money anyway, so the enforcement path is asserted
directly rather than assumed.
"""

import pytest

from qmesha.policy_engine import (
    PolicyEngine,
    PolicyRule,
    get_policy_engine,
)
from qmesha.tools.commerce_tools import (
    BudgetExceededError,
    RevenueShareConfig,
    calculate_revenue_share,
    get_budget_status,
    get_usage_history,
    meter_usage,
    reset_budget,
)


class TestMetering:
    """Test usage metering."""

    @pytest.mark.asyncio
    async def test_meter_single_usage(self):
        result = await meter_usage(
            service_id="test-service",
            units=1,
            unit_cost_usd=0.05,
            caller_id="test-caller",
        )
        assert result["service_id"] == "test-service"
        assert result["total_cost_usd"] == 0.05
        assert result["units"] == 1
        assert "record_id" in result

    @pytest.mark.asyncio
    async def test_meter_multiple_units(self):
        result = await meter_usage(
            service_id="test-service",
            units=10,
            unit_cost_usd=0.01,
            caller_id="test-caller-2",
        )
        assert result["total_cost_usd"] == 0.10

    @pytest.mark.asyncio
    async def test_usage_history(self):
        await meter_usage("svc-1", 1, 0.01, "history-test")
        await meter_usage("svc-2", 2, 0.02, "history-test")
        history = await get_usage_history(caller_id="history-test")
        assert len(history) >= 2


class TestPolicyEnforcement:
    """Spending must pass the policy engine before it is recorded."""

    @pytest.mark.asyncio
    async def test_spend_over_per_action_limit_is_refused(self):
        engine = PolicyEngine(
            rules=[PolicyRule(rule_id="cap", action="*", condition="max_cost", threshold=1.00)]
        )
        with pytest.raises(BudgetExceededError, match="denied by policy"):
            await meter_usage("expensive", 1, 5.00, "capped-caller", policy_engine=engine)

    @pytest.mark.asyncio
    async def test_refused_spend_is_not_recorded(self):
        """
        A blocked spend must not appear in the ledger or the running total.

        This is the regression that matters: the previous implementation warned
        and then recorded the spend regardless.
        """
        engine = PolicyEngine(
            rules=[PolicyRule(rule_id="cap", action="*", condition="max_cost", threshold=1.00)]
        )
        with pytest.raises(BudgetExceededError):
            await meter_usage("pricey", 1, 50.00, "ledger-caller", policy_engine=engine)

        status = await get_budget_status("ledger-caller")
        assert status["total_spent_usd"] == 0.0
        assert await get_usage_history(caller_id="ledger-caller") == []

    @pytest.mark.asyncio
    async def test_cumulative_ceiling_blocks_accumulated_small_spends(self):
        """
        Many individually-permissible spends must not exceed the total ceiling.

        A per-action limit alone cannot catch this, which is why the cumulative
        rule exists.
        """
        engine = PolicyEngine(
            rules=[
                PolicyRule(
                    rule_id="total",
                    action="*",
                    condition="cumulative_budget",
                    threshold=2.50,
                )
            ]
        )
        await meter_usage("svc", 1, 1.00, "creep", policy_engine=engine)
        await meter_usage("svc", 1, 1.00, "creep", policy_engine=engine)
        with pytest.raises(BudgetExceededError, match="Cumulative spend"):
            await meter_usage("svc", 1, 1.00, "creep", policy_engine=engine)

        status = await get_budget_status("creep")
        assert status["total_spent_usd"] == 2.00

    @pytest.mark.asyncio
    async def test_high_cost_spend_escalates_for_approval(self):
        engine = PolicyEngine(
            rules=[
                PolicyRule(
                    rule_id="approve",
                    action="*",
                    condition="require_approval",
                    threshold=10.00,
                )
            ]
        )
        with pytest.raises(BudgetExceededError, match="requires human approval"):
            await meter_usage("premium", 1, 42.00, "escalate", policy_engine=engine)

        pending = engine.get_pending_approvals()
        assert len(pending) == 1
        assert pending[0]["estimated_cost_usd"] == 42.00
        assert "premium" in pending[0]["description"]
        # The spend is queued, not performed.
        assert (await get_budget_status("escalate"))["total_spent_usd"] == 0.0

    @pytest.mark.asyncio
    async def test_decision_payload_is_attached_to_the_error(self):
        """Callers need the decision to explain the refusal to a user."""
        engine = PolicyEngine(
            rules=[PolicyRule(rule_id="cap", action="*", condition="max_cost", threshold=0.10)]
        )
        with pytest.raises(BudgetExceededError) as excinfo:
            await meter_usage("svc", 1, 1.00, "payload", policy_engine=engine)
        assert excinfo.value.decision["denied"] is True
        assert "exceeds limit" in excinfo.value.decision["reason"]

    @pytest.mark.asyncio
    async def test_shared_engine_is_used_by_default(self):
        """
        Omitting the engine must not skip enforcement.

        The default has to be the shared engine, otherwise a caller could evade
        limits simply by not passing one.
        """
        shared = get_policy_engine()
        shared._rules.append(  # noqa: SLF001 - exercising the shared instance
            PolicyRule(rule_id="test-cap", action="*", condition="max_cost", threshold=0.05)
        )
        with pytest.raises(BudgetExceededError):
            await meter_usage("svc", 1, 1.00, "default-engine")

    @pytest.mark.asyncio
    async def test_allowed_spend_records_context_metadata(self):
        engine = PolicyEngine(rules=[])
        result = await meter_usage(
            "svc",
            2,
            0.25,
            "metadata-caller",
            metadata={"purpose": "integration test"},
            policy_engine=engine,
        )
        assert result["total_cost_usd"] == 0.50


class TestRevenueShare:
    """Test revenue share calculation."""

    @pytest.mark.asyncio
    async def test_default_revenue_share(self):
        usage = {"total_cost_usd": 1.00, "record_id": "test-123"}
        result = await calculate_revenue_share(usage)
        assert result["total_revenue_usd"] == 1.00
        assert result["platform"]["amount_usd"] == 0.10  # 10%
        assert result["provider"]["amount_usd"] == 0.70  # 70%
        assert result["agent"]["amount_usd"] == 0.15  # 15%
        assert result["treasury"]["amount_usd"] == 0.05  # 5%

    @pytest.mark.asyncio
    async def test_custom_revenue_share(self):
        config = RevenueShareConfig(
            platform_share=0.20,
            provider_share=0.60,
            agent_share=0.15,
            treasury_share=0.05,
        )
        usage = {"total_cost_usd": 10.00, "record_id": "test-456"}
        result = await calculate_revenue_share(usage, config=config)
        assert result["platform"]["amount_usd"] == 2.00
        assert result["provider"]["amount_usd"] == 6.00

    @pytest.mark.asyncio
    async def test_zero_cost_revenue_share(self):
        usage = {"total_cost_usd": 0.0, "record_id": "test-zero"}
        result = await calculate_revenue_share(usage)
        assert result["platform"]["amount_usd"] == 0.0


class TestBudgetManagement:
    """Test budget tracking."""

    @pytest.mark.asyncio
    async def test_budget_status(self):
        await reset_budget("budget-test")
        status = await get_budget_status("budget-test")
        assert status["total_spent_usd"] == 0.0
        assert status["caller_id"] == "budget-test"

    @pytest.mark.asyncio
    async def test_budget_accumulates(self):
        await reset_budget("accumulate-test")
        await meter_usage("svc", 1, 1.00, "accumulate-test")
        await meter_usage("svc", 1, 2.00, "accumulate-test")
        status = await get_budget_status("accumulate-test")
        assert status["total_spent_usd"] == 3.00

    @pytest.mark.asyncio
    async def test_budget_reset(self):
        await meter_usage("svc", 1, 5.00, "reset-test")
        result = await reset_budget("reset-test")
        assert result["previous_spend_usd"] == 5.00
        status = await get_budget_status("reset-test")
        assert status["total_spent_usd"] == 0.0
