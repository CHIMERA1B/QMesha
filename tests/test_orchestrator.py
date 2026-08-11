"""Tests for the QMesha Orchestrator."""

import pytest

from qmesha.orchestrator import (
    GoalCategory,
    OrchestratorState,
    QMeshaOrchestrator,
    classify_goal,
)


class TestGoalClassification:
    """Test goal classification logic."""

    @pytest.mark.asyncio
    async def test_classify_research(self):
        state = OrchestratorState(goal="Research quantum computing trends")
        result = await classify_goal(state)
        assert result.category == GoalCategory.RESEARCH

    @pytest.mark.asyncio
    async def test_classify_deal_sourcing(self):
        state = OrchestratorState(goal="Source deals on TrustMRR")
        result = await classify_goal(state)
        assert result.category == GoalCategory.DEAL_SOURCING

    @pytest.mark.asyncio
    async def test_classify_commerce(self):
        state = OrchestratorState(goal="Buy a subscription to the data service")
        result = await classify_goal(state)
        assert result.category == GoalCategory.COMMERCE

    @pytest.mark.asyncio
    async def test_classify_council(self):
        state = OrchestratorState(goal="Council deliberate on expansion strategy")
        result = await classify_goal(state)
        assert result.category == GoalCategory.COUNCIL

    @pytest.mark.asyncio
    async def test_classify_tool_discovery(self):
        state = OrchestratorState(goal="Find tool for image generation MCP")
        result = await classify_goal(state)
        assert result.category == GoalCategory.TOOL_DISCOVERY

    @pytest.mark.asyncio
    async def test_classify_self_improvement(self):
        state = OrchestratorState(goal="Improve the orchestrator performance")
        result = await classify_goal(state)
        assert result.category == GoalCategory.SELF_IMPROVEMENT

    @pytest.mark.asyncio
    async def test_classify_general(self):
        state = OrchestratorState(goal="Hello world")
        result = await classify_goal(state)
        assert result.category == GoalCategory.GENERAL


class TestOrchestratorState:
    """Test OrchestratorState model."""

    def test_default_state(self):
        state = OrchestratorState(goal="test")
        assert state.goal == "test"
        assert state.category is None
        assert state.completed is False
        assert state.cost_usd == 0.0
        assert state.iteration == 0
        assert state.goal_id  # Should have a UUID

    def test_state_with_context(self):
        state = OrchestratorState(
            goal="test",
            context={"key": "value"},
        )
        assert state.context == {"key": "value"}


class TestQMeshaOrchestrator:
    """Test the full orchestrator."""

    @pytest.mark.asyncio
    async def test_handle_goal_returns_result(self):
        orchestrator = QMeshaOrchestrator()
        result = await orchestrator.handle_goal("Research AI safety")
        assert "goal_id" in result
        assert "status" in result
        assert "category" in result
        assert result["category"] == "research"

    @pytest.mark.asyncio
    async def test_handle_goal_with_context(self):
        orchestrator = QMeshaOrchestrator()
        result = await orchestrator.handle_goal(
            "Find tools for data analysis",
            context={"priority": "high"},
        )
        assert result["status"] in ("completed", "incomplete")
