"""
QMesha Orchestrator — LangGraph-based multi-agent orchestration engine.

Implements the OODA loop (Observe → Orient → Decide → Act) with:
- Dynamic MCP market node for tool discovery
- rent_* pattern for external capabilities
- QMeshaCouncil deliberation for complex decisions
- AutoResearch triggers for self-improvement
- HOTL governance checkpoints
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

import structlog
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, StateGraph
from pydantic import BaseModel, Field

from qmesha.config import settings
from qmesha.policy_engine import PolicyDecision, PolicyEngine
from qmesha.self_opt.autoresearch_loop import run_autoresearch_loop
from qmesha.tools.commerce_tools import calculate_revenue_share, meter_usage
from qmesha.tools.obsidian_wiki_tools import create_wiki_page, query_wiki_graph
from qmesha.tools.rentanagent_tools import rent_agent_for_task, rent_x402_service
from qmesha.tracing import (
    get_langsmith_callbacks,
    initialize_tracing,
)

logger = structlog.get_logger(__name__)


# ═══════════════════════════════════════════════════════════════
# State Models
# ═══════════════════════════════════════════════════════════════


class GoalCategory(StrEnum):
    """Classification of incoming goals for routing."""

    RESEARCH = "research"
    COMMERCE = "commerce"
    DEAL_SOURCING = "deal_sourcing"
    COUNCIL = "council"
    TOOL_DISCOVERY = "tool_discovery"
    SELF_IMPROVEMENT = "self_improvement"
    GENERAL = "general"


class OrchestratorState(BaseModel):
    """Shared state flowing through the LangGraph orchestration graph."""

    goal_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    goal: str = ""
    category: GoalCategory | None = None
    context: dict[str, Any] = Field(default_factory=dict)
    memory_results: list[dict[str, Any]] = Field(default_factory=list)
    tool_results: list[dict[str, Any]] = Field(default_factory=list)
    council_decision: dict[str, Any] | None = None
    policy_decision: PolicyDecision | None = None
    final_result: dict[str, Any] | None = None
    errors: list[str] = Field(default_factory=list)
    iteration: int = 0
    max_iterations: int = 10
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    completed: bool = False
    cost_usd: float = 0.0


# ═══════════════════════════════════════════════════════════════
# Orchestrator Node Functions
# ═══════════════════════════════════════════════════════════════


async def classify_goal(state: OrchestratorState) -> OrchestratorState:
    """Observe: Classify the incoming goal to determine routing."""
    goal_lower = state.goal.lower()

    if any(kw in goal_lower for kw in ["research", "analyze", "investigate", "study"]):
        state.category = GoalCategory.RESEARCH
    elif any(kw in goal_lower for kw in ["source deals", "acquire", "invest", "vc"]):
        state.category = GoalCategory.DEAL_SOURCING
    elif any(kw in goal_lower for kw in ["buy", "sell", "pay", "subscribe", "commerce"]):
        state.category = GoalCategory.COMMERCE
    elif any(kw in goal_lower for kw in ["council", "deliberate", "vote", "decide"]):
        state.category = GoalCategory.COUNCIL
    elif any(kw in goal_lower for kw in ["find tool", "discover", "mcp", "marketplace"]):
        state.category = GoalCategory.TOOL_DISCOVERY
    elif any(kw in goal_lower for kw in ["improve", "optimize", "self-improve", "upgrade"]):
        state.category = GoalCategory.SELF_IMPROVEMENT
    else:
        state.category = GoalCategory.GENERAL

    logger.info("goal_classified", goal_id=state.goal_id, category=state.category.value)
    return state


async def consult_memory(state: OrchestratorState) -> OrchestratorState:
    """Orient: Query the Obsidian Wiki knowledge graph for relevant context."""
    try:
        results = await query_wiki_graph(
            query=state.goal,
            max_results=5,
        )
        state.memory_results = results
        logger.info("memory_consulted", goal_id=state.goal_id, results_count=len(results))
    except Exception as e:
        logger.warning("memory_query_failed", error=str(e))
        state.errors.append(f"Memory query failed: {e}")

    return state


async def check_policy(state: OrchestratorState) -> OrchestratorState:
    """Orient: Check HOTL policy engine before proceeding."""
    engine = PolicyEngine()
    decision = await engine.evaluate(
        action=state.category.value if state.category else "general",
        estimated_cost_usd=state.cost_usd,
        context={"goal": state.goal, "category": state.category},
    )
    state.policy_decision = decision

    if decision.denied:
        logger.warning(
            "policy_denied",
            goal_id=state.goal_id,
            reason=decision.reason,
        )
        state.errors.append(f"Policy denied: {decision.reason}")
        state.completed = True

    return state


async def execute_research(state: OrchestratorState) -> OrchestratorState:
    """Act: Execute research via AutoResearch loop."""
    try:
        result = await run_autoresearch_loop(
            research_directive=state.goal,
            target_module="main",
            max_iterations=settings.autoresearch_max_iterations,
        )
        state.tool_results.append({"type": "research", "result": result})
        state.final_result = result
        state.completed = True
        logger.info("research_completed", goal_id=state.goal_id)
    except Exception as e:
        logger.error("research_failed", error=str(e))
        state.errors.append(f"Research failed: {e}")

    return state


async def execute_deal_sourcing(state: OrchestratorState) -> OrchestratorState:
    """Act: Source deals via the Agentic VC Layer."""
    from qmesha.vc_layer.agentic_vc_tools import source_deals

    try:
        deals = await source_deals(
            criteria=state.goal,
            max_results=10,
        )
        state.tool_results.append({"type": "deal_sourcing", "deals": deals})
        state.final_result = {"deals_found": len(deals), "deals": deals}
        state.completed = True
        logger.info("deals_sourced", goal_id=state.goal_id, count=len(deals))
    except Exception as e:
        logger.error("deal_sourcing_failed", error=str(e))
        state.errors.append(f"Deal sourcing failed: {e}")

    return state


async def execute_commerce(state: OrchestratorState) -> OrchestratorState:
    """Act: Execute commerce operations via x402 + metered billing."""
    try:
        result = await rent_x402_service(
            service_description=state.goal,
            max_cost_usd=settings.max_spend_per_action_usd,
        )
        usage = await meter_usage(
            service_id=result.get("service_id", "unknown"),
            units=1,
            unit_cost_usd=result.get("cost_usd", 0),
        )
        revenue = await calculate_revenue_share(usage)

        state.tool_results.append(
            {
                "type": "commerce",
                "service_result": result,
                "metering": usage,
                "revenue_share": revenue,
            }
        )
        state.cost_usd += result.get("cost_usd", 0)
        state.final_result = result
        state.completed = True
        logger.info("commerce_completed", goal_id=state.goal_id, cost=state.cost_usd)
    except Exception as e:
        logger.error("commerce_failed", error=str(e))
        state.errors.append(f"Commerce failed: {e}")

    return state


async def execute_council(state: OrchestratorState) -> OrchestratorState:
    """Act: Convene QMeshaCouncil for deliberation."""
    from qmesha.agents.meta_agent import QMeshaCouncil

    try:
        council = QMeshaCouncil()
        decision = await council.deliberate(
            topic=state.goal,
            context=state.memory_results,
        )
        state.council_decision = decision
        state.final_result = decision
        state.completed = True
        logger.info("council_completed", goal_id=state.goal_id)
    except Exception as e:
        logger.error("council_failed", error=str(e))
        state.errors.append(f"Council failed: {e}")

    return state


async def execute_tool_discovery(state: OrchestratorState) -> OrchestratorState:
    """Act: Search MCP marketplaces for optimal tools."""
    from qmesha.tools.x402_market_tools import find_optimal_mcps

    try:
        tools = await find_optimal_mcps(
            capability_needed=state.goal,
            max_results=10,
        )
        state.tool_results.append({"type": "tool_discovery", "tools": tools})
        state.final_result = {"tools_found": len(tools), "tools": tools}
        state.completed = True
        logger.info("tools_discovered", goal_id=state.goal_id, count=len(tools))
    except Exception as e:
        logger.error("tool_discovery_failed", error=str(e))
        state.errors.append(f"Tool discovery failed: {e}")

    return state


async def execute_self_improvement(state: OrchestratorState) -> OrchestratorState:
    """Act: Trigger self-improvement via AutoResearch."""
    try:
        result = await run_autoresearch_loop(
            research_directive=f"Improve QMesha: {state.goal}",
            target_module="self",
            max_iterations=settings.autoresearch_max_iterations,
        )
        state.tool_results.append({"type": "self_improvement", "result": result})
        state.final_result = result
        state.completed = True
        logger.info("self_improvement_completed", goal_id=state.goal_id)
    except Exception as e:
        logger.error("self_improvement_failed", error=str(e))
        state.errors.append(f"Self-improvement failed: {e}")

    return state


async def execute_general(state: OrchestratorState) -> OrchestratorState:
    """Act: Handle general goals via rent_agent pattern."""
    try:
        result = await rent_agent_for_task(
            task_description=state.goal,
            context=state.memory_results,
        )
        state.tool_results.append({"type": "general", "result": result})
        state.final_result = result
        state.completed = True
        logger.info("general_task_completed", goal_id=state.goal_id)
    except Exception as e:
        logger.error("general_task_failed", error=str(e))
        state.errors.append(f"General task failed: {e}")

    return state


async def log_to_wiki(state: OrchestratorState) -> OrchestratorState:
    """Post-action: Write results to the Obsidian Wiki for memory."""
    if state.final_result:
        try:
            await create_wiki_page(
                title=f"Goal_{state.goal_id[:8]}",
                content=(
                    f"# Goal: {state.goal}\n\n"
                    f"**Category:** {state.category.value if state.category else 'unknown'}\n"
                    f"**Completed:** {state.created_at}\n"
                    f"**Cost:** ${state.cost_usd:.4f}\n\n"
                    f"## Result\n\n```json\n{state.final_result}\n```\n"
                ),
                folder="Experiments",
                tags=["goal", state.category.value if state.category else "general"],
            )
            logger.info("wiki_logged", goal_id=state.goal_id)
        except Exception as e:
            logger.warning("wiki_log_failed", error=str(e))

    return state


# ═══════════════════════════════════════════════════════════════
# Graph Router
# ═══════════════════════════════════════════════════════════════


def route_by_category(state: OrchestratorState) -> str:
    """Route to the appropriate execution node based on goal category."""
    if state.completed or state.policy_decision and state.policy_decision.denied:
        return "log_to_wiki"

    routing = {
        GoalCategory.RESEARCH: "execute_research",
        GoalCategory.DEAL_SOURCING: "execute_deal_sourcing",
        GoalCategory.COMMERCE: "execute_commerce",
        GoalCategory.COUNCIL: "execute_council",
        GoalCategory.TOOL_DISCOVERY: "execute_tool_discovery",
        GoalCategory.SELF_IMPROVEMENT: "execute_self_improvement",
        GoalCategory.GENERAL: "execute_general",
    }
    # The category is unset until classification runs, so an unclassified state
    # falls through to the general handler rather than failing the lookup.
    if state.category is None:
        return "execute_general"
    return routing.get(state.category, "execute_general")


# ═══════════════════════════════════════════════════════════════
# Build the LangGraph
# ═══════════════════════════════════════════════════════════════


def build_orchestrator_graph() -> StateGraph[OrchestratorState, None, Any, Any]:
    """Construct the QMesha orchestration graph."""
    graph: StateGraph[OrchestratorState, None, Any, Any] = StateGraph(OrchestratorState)

    # Add nodes
    graph.add_node("classify_goal", classify_goal)
    graph.add_node("consult_memory", consult_memory)
    graph.add_node("check_policy", check_policy)
    graph.add_node("execute_research", execute_research)
    graph.add_node("execute_deal_sourcing", execute_deal_sourcing)
    graph.add_node("execute_commerce", execute_commerce)
    graph.add_node("execute_council", execute_council)
    graph.add_node("execute_tool_discovery", execute_tool_discovery)
    graph.add_node("execute_self_improvement", execute_self_improvement)
    graph.add_node("execute_general", execute_general)
    graph.add_node("log_to_wiki", log_to_wiki)

    # Define edges (OODA flow)
    graph.set_entry_point("classify_goal")
    graph.add_edge("classify_goal", "consult_memory")
    graph.add_edge("consult_memory", "check_policy")
    graph.add_conditional_edges("check_policy", route_by_category)

    # All execution nodes lead to wiki logging
    for node in [
        "execute_research",
        "execute_deal_sourcing",
        "execute_commerce",
        "execute_council",
        "execute_tool_discovery",
        "execute_self_improvement",
        "execute_general",
    ]:
        graph.add_edge(node, "log_to_wiki")

    graph.add_edge("log_to_wiki", END)

    return graph


# ═══════════════════════════════════════════════════════════════
# Public API
# ═══════════════════════════════════════════════════════════════


class QMeshaOrchestrator:
    """
    Main entry point for the QMesha agentic platform.

    Usage:
        orchestrator = QMeshaOrchestrator()
        result = await orchestrator.handle_goal("Research quantum computing trends")
    """

    def __init__(self) -> None:
        self._graph = build_orchestrator_graph()
        self._compiled = self._graph.compile()
        self._tracing_status = initialize_tracing()
        logger.info(
            "orchestrator_initialized",
            tracing=self._tracing_status,
        )

    async def handle_goal(self, goal: str, context: dict[str, Any] | None = None) -> dict[str, Any]:
        """
        Process a goal through the full orchestration pipeline.

        Args:
            goal: Natural language description of the goal.
            context: Optional additional context dict.

        Returns:
            Dict containing the final result, errors, and metadata.
        """
        initial_state = OrchestratorState(
            goal=goal,
            context=context or {},
        )

        logger.info("goal_received", goal_id=initial_state.goal_id, goal=goal)

        try:
            # Pass LangSmith callbacks for automatic trace collection
            callbacks = get_langsmith_callbacks()
            # RunnableConfig is a TypedDict, so the mapping is built as one rather
            # than as a plain dict that would not satisfy the overloads.
            config: RunnableConfig = {"callbacks": callbacks} if callbacks else {}
            result = await self._compiled.ainvoke(initial_state, config=config)
            # LangGraph may return a dict or the state object
            if isinstance(result, dict):
                final_state = (
                    OrchestratorState(
                        **{
                            k: v
                            for k, v in result.items()
                            if k in OrchestratorState.__dataclass_fields__
                        }
                    )
                    if hasattr(OrchestratorState, "__dataclass_fields__")
                    else result
                )
            else:
                final_state = result
        except Exception as e:
            logger.error("orchestration_failed", goal_id=initial_state.goal_id, error=str(e))
            return {
                "goal_id": initial_state.goal_id,
                "status": "error",
                "error": str(e),
                "goal": goal,
            }

        # Handle both dict and object returns
        if isinstance(final_state, dict):
            return {
                "goal_id": final_state.get("goal_id", initial_state.goal_id),
                "status": "completed" if final_state.get("completed") else "incomplete",
                "category": final_state.get("category", {}).value
                if hasattr(final_state.get("category"), "value")
                else final_state.get("category"),
                "result": final_state.get("final_result"),
                "cost_usd": final_state.get("cost_usd", 0),
                "errors": final_state.get("errors", []),
                "tool_results_count": len(final_state.get("tool_results", [])),
                "memory_hits": len(final_state.get("memory_results", [])),
            }

        return {
            "goal_id": final_state.goal_id,
            "status": "completed" if final_state.completed else "incomplete",
            "category": final_state.category.value if final_state.category else None,
            "result": final_state.final_result,
            "cost_usd": final_state.cost_usd,
            "errors": final_state.errors,
            "tool_results_count": len(final_state.tool_results),
            "memory_hits": len(final_state.memory_results),
        }

    async def handle_goal_stream(
        self, goal: str, context: dict[str, Any] | None = None
    ) -> AsyncIterator[Any]:
        """Stream orchestration events as they occur."""
        initial_state = OrchestratorState(
            goal=goal,
            context=context or {},
        )

        async for event in self._compiled.astream(initial_state):
            yield event
