"""Tests for the QMesha Policy Engine."""

import pytest

from qmesha.policy_engine import PolicyDecision, PolicyEngine, PolicyRule


class TestPolicyEngine:
    """Test HOTL policy enforcement."""

    @pytest.fixture
    def engine(self):
        return PolicyEngine()

    @pytest.mark.asyncio
    async def test_allow_low_cost_action(self, engine):
        decision = await engine.evaluate(action="research", estimated_cost_usd=1.0)
        assert decision.allowed is True
        assert decision.denied is False

    @pytest.mark.asyncio
    async def test_deny_over_limit(self, engine):
        decision = await engine.evaluate(action="commerce", estimated_cost_usd=100.0)
        # Should either deny or require approval depending on threshold
        assert decision.denied or decision.requires_approval

    @pytest.mark.asyncio
    async def test_blocklist_enforcement(self, engine):
        decision = await engine.evaluate(
            action="general",
            context={"goal": "delete_all records from database"},
        )
        assert decision.denied is True
        assert "blocked" in decision.reason.lower() or "restricted" in decision.reason.lower()

    @pytest.mark.asyncio
    async def test_custom_rules(self):
        rules = [
            PolicyRule(
                rule_id="test_rule",
                action="*",
                condition="max_cost",
                threshold=0.50,
            ),
        ]
        engine = PolicyEngine(rules=rules)
        decision = await engine.evaluate(action="test", estimated_cost_usd=1.0)
        assert decision.denied is True

    @pytest.mark.asyncio
    async def test_approval_workflow(self, engine):
        # Request approval
        request = await engine.request_approval(
            action="escrow",
            description="Create escrow for $5000 deal",
            estimated_cost_usd=5000.0,
        )
        assert request["status"] == "pending"
        assert "approval_id" in request

        # Grant approval
        granted = await engine.grant_approval(request["approval_id"])
        assert granted["status"] == "approved"

    @pytest.mark.asyncio
    async def test_deny_approval(self, engine):
        request = await engine.request_approval(
            action="commerce",
            description="Large purchase",
        )
        denied = await engine.deny_approval(request["approval_id"], reason="Too expensive")
        assert denied["status"] == "denied"
        assert denied["denial_reason"] == "Too expensive"

    def test_pending_approvals(self, engine):
        import asyncio

        asyncio.run(engine.request_approval("test", "Test action"))
        pending = engine.get_pending_approvals()
        assert len(pending) == 1


class TestPolicyDecision:
    """Test PolicyDecision model."""

    def test_allowed_decision(self):
        d = PolicyDecision(allowed=True, reason="OK")
        assert d.allowed is True
        assert d.denied is False
        assert d.requires_approval is False

    def test_denied_decision(self):
        d = PolicyDecision(allowed=False, denied=True, reason="Over limit")
        assert d.denied is True
        assert d.allowed is False

    def test_to_dict(self):
        d = PolicyDecision(allowed=True, reason="Test")
        result = d.to_dict()
        assert "allowed" in result
        assert "evaluated_at" in result
