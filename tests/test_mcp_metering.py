"""
Governance tests for ``call_mcp_with_metering``.

These exist because the function previously accepted ``max_cost_usd``, logged a
comment reading "Check cost policy", and then dispatched the call without ever
consulting the policy engine. Every test here asserts *ordering* as much as
outcome: a limit evaluated after execution is not a limit.
"""

from __future__ import annotations

from typing import Any

import pytest

from qmesha.policy_engine import PolicyEngine, PolicyRule, reset_policy_engine
from qmesha.tools import x402_market_tools
from qmesha.tools.commerce_tools import get_budget_status, reset_budget


@pytest.fixture(autouse=True)
async def _clean_state():
    """Each test starts with an empty ledger and a fresh engine."""
    reset_policy_engine()
    await reset_budget("test-agent")
    yield
    reset_policy_engine()
    await reset_budget("test-agent")


@pytest.fixture
def dispatch_recorder(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """
    Replace the transport with a recorder.

    Recording whether the downstream call happened is the only way to prove the
    policy check precedes it; asserting on the return value alone cannot
    distinguish "refused" from "executed then reported as refused".
    """
    calls: list[dict[str, Any]] = []

    async def fake_execute(mcp_id: str, tool_name: str, parameters: dict[str, Any]):
        calls.append({"mcp_id": mcp_id, "tool_name": tool_name, "parameters": parameters})
        return {"data": {"ok": True}, "cost_usd": 0.01}

    monkeypatch.setattr(x402_market_tools, "_execute_mcp_call", fake_execute)
    return calls


class TestRefusalPrecedesExecution:
    async def test_over_limit_call_is_denied(self, dispatch_recorder) -> None:
        result = await x402_market_tools.call_mcp_with_metering(
            mcp_id="srv",
            tool_name="expensive",
            parameters={},
            caller_id="test-agent",
            max_cost_usd=999.0,
        )
        assert result["status"] == "denied"
        assert "exceeds limit" in result["reason"]

    async def test_denied_call_never_reaches_the_server(self, dispatch_recorder) -> None:
        # The point of the whole exercise: the downstream tool must not run.
        await x402_market_tools.call_mcp_with_metering(
            mcp_id="srv",
            tool_name="expensive",
            parameters={},
            caller_id="test-agent",
            max_cost_usd=999.0,
        )
        assert dispatch_recorder == [], "a refused call must not be dispatched"

    async def test_denied_call_costs_nothing(self, dispatch_recorder) -> None:
        await x402_market_tools.call_mcp_with_metering(
            mcp_id="srv",
            tool_name="expensive",
            parameters={},
            caller_id="test-agent",
            max_cost_usd=999.0,
        )
        status = await get_budget_status("test-agent")
        assert status["total_spent_usd"] == 0.0
        assert status["usage_count"] == 0

    async def test_permitted_call_is_dispatched(self, dispatch_recorder) -> None:
        result = await x402_market_tools.call_mcp_with_metering(
            mcp_id="srv",
            tool_name="cheap",
            parameters={"x": 1},
            caller_id="test-agent",
            max_cost_usd=0.05,
        )
        assert result["status"] == "success"
        assert len(dispatch_recorder) == 1
        assert dispatch_recorder[0]["parameters"] == {"x": 1}

    async def test_permitted_call_is_recorded(self, dispatch_recorder) -> None:
        await x402_market_tools.call_mcp_with_metering(
            mcp_id="srv",
            tool_name="cheap",
            parameters={},
            caller_id="test-agent",
            max_cost_usd=0.05,
        )
        status = await get_budget_status("test-agent")
        assert status["total_spent_usd"] > 0
        assert status["usage_count"] == 1


class TestDeclaredCeilingCannotWidenTheBudget:
    async def test_caller_cannot_exceed_configured_limit(
        self, dispatch_recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """
        A caller asking for a larger budget than the operator configured is still
        refused. Were it otherwise, the limit would be advisory: any agent could
        opt out of governance by declaring a bigger number.
        """
        from qmesha.config import settings

        monkeypatch.setattr(settings, "max_spend_per_action_usd", 1.0)
        reset_policy_engine()

        result = await x402_market_tools.call_mcp_with_metering(
            mcp_id="srv",
            tool_name="tool",
            parameters={},
            caller_id="test-agent",
            max_cost_usd=500.0,
        )
        assert result["status"] == "denied"
        assert dispatch_recorder == []

    async def test_caller_can_tighten_the_budget(
        self, dispatch_recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A stricter ceiling than the configured one is honoured."""
        from qmesha.config import settings

        monkeypatch.setattr(settings, "max_spend_per_action_usd", 100.0)
        monkeypatch.setattr(settings, "require_human_approval_above_usd", 100.0)
        reset_policy_engine()

        result = await x402_market_tools.call_mcp_with_metering(
            mcp_id="srv",
            tool_name="tool",
            parameters={},
            caller_id="test-agent",
            max_cost_usd=0.02,
        )
        assert result["status"] == "success"


class TestApprovalEscalation:
    async def test_call_above_threshold_is_escalated_not_executed(
        self, dispatch_recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from qmesha.config import settings

        monkeypatch.setattr(settings, "max_spend_per_action_usd", 100.0)
        monkeypatch.setattr(settings, "require_human_approval_above_usd", 1.0)
        reset_policy_engine()

        result = await x402_market_tools.call_mcp_with_metering(
            mcp_id="srv",
            tool_name="tool",
            parameters={},
            caller_id="test-agent",
            max_cost_usd=50.0,
        )
        assert result["status"] == "pending_approval"
        assert dispatch_recorder == [], "an unapproved call must not run"


class TestCumulativeCeiling:
    async def test_many_small_calls_cannot_exceed_the_budget(
        self, dispatch_recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """
        Individually-permitted calls must still be stopped once the total would
        breach the ceiling, otherwise the per-action limit is trivially bypassed
        by splitting a large spend into small ones.
        """
        engine = PolicyEngine(
            rules=[
                PolicyRule(
                    rule_id="ceiling",
                    action="*",
                    condition="cumulative_budget",
                    threshold=0.03,
                )
            ]
        )
        from qmesha import policy_engine as pe

        monkeypatch.setattr(pe, "_default_engine", engine)

        statuses = []
        for _ in range(5):
            outcome = await x402_market_tools.call_mcp_with_metering(
                mcp_id="srv",
                tool_name="tool",
                parameters={},
                caller_id="test-agent",
                max_cost_usd=0.01,
            )
            statuses.append(outcome["status"])

        assert "denied" in statuses, "the ceiling must eventually refuse a call"
        # Dispatches stop once the ceiling is reached rather than continuing.
        assert len(dispatch_recorder) < 5


class TestFailureHandling:
    async def test_transport_failure_costs_nothing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def failing_execute(mcp_id: str, tool_name: str, parameters: dict[str, Any]):
            raise ConnectionError("server unreachable")

        monkeypatch.setattr(x402_market_tools, "_execute_mcp_call", failing_execute)

        result = await x402_market_tools.call_mcp_with_metering(
            mcp_id="srv",
            tool_name="tool",
            parameters={},
            caller_id="test-agent",
            max_cost_usd=0.02,
        )
        assert result["status"] == "error"
        assert result["cost_usd"] == 0
        status = await get_budget_status("test-agent")
        assert status["total_spent_usd"] == 0.0, "a failed call must not be billed"
