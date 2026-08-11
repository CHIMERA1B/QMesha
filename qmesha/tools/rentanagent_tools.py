"""
RentAnAgent Tools — Dynamic agent rental and delegation.

.. warning::

   **Roadmap component, not production capability.** The agent pool is a static
   fixture, no external agent is contacted, and several parameters are accepted
   for interface stability without yet influencing behaviour. Functions here
   return illustrative shapes rather than real results. See the feature status
   table in the README.

Models the rent_* pattern for delegating tasks to external agents or services
with metering, SLA tracking, and fallback logic.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import structlog

from qmesha.config import settings

logger = structlog.get_logger(__name__)


# ═══════════════════════════════════════════════════════════════
# Agent Rental
# ═══════════════════════════════════════════════════════════════


async def rent_agent_for_task(
    task_description: str,
    context: list[dict[str, Any]] | None = None,
    max_cost_usd: float | None = None,
    preferred_agent_type: str | None = None,
    timeout_seconds: float = 60.0,
) -> dict[str, Any]:
    """
    Rent an external agent to perform a task.

    Searches available agent pools, selects the best match,
    delegates the task, and returns the result with cost tracking.

    Args:
        task_description: Natural language task description.
        context: Optional context from memory/previous steps.
        max_cost_usd: Maximum budget for this rental.
        preferred_agent_type: Optional preferred agent specialization.
        timeout_seconds: Maximum time to wait for result.

    Returns:
        Dict with agent result, cost, and performance metrics.
    """
    rental_id = str(uuid.uuid4())
    max_cost = max_cost_usd or settings.max_spend_per_action_usd

    logger.info(
        "agent_rental_started",
        rental_id=rental_id,
        task=task_description[:100],
        max_cost=max_cost,
    )

    # Find available agents
    available_agents = await _discover_agents(
        capability=task_description,
        agent_type=preferred_agent_type,
    )

    if not available_agents:
        logger.warning("no_agents_available", rental_id=rental_id)
        return {
            "rental_id": rental_id,
            "status": "no_agents_available",
            "task": task_description,
            "result": None,
        }

    # Select best agent (by rating and price)
    selected = _select_best_agent(available_agents, max_cost)

    # Delegate task
    start_time = datetime.now(UTC)
    try:
        result = await _delegate_to_agent(
            agent=selected,
            task=task_description,
            context=context,
            timeout=timeout_seconds,
        )
    except Exception as e:
        logger.error("agent_delegation_failed", rental_id=rental_id, error=str(e))
        return {
            "rental_id": rental_id,
            "status": "failed",
            "error": str(e),
            "agent_id": selected.get("id"),
        }

    duration = (datetime.now(UTC) - start_time).total_seconds()

    return {
        "rental_id": rental_id,
        "status": "completed",
        "agent_id": selected.get("id"),
        "agent_name": selected.get("name"),
        "result": result,
        "cost_usd": selected.get("price_usd", 0.01),
        "duration_seconds": duration,
        "timestamp": datetime.now(UTC).isoformat(),
    }


async def rent_x402_service(
    service_description: str,
    max_cost_usd: float | None = None,
    # Accepted for interface stability; payment routing is not yet implemented,
    # so the value is recorded rather than acted upon.
    payment_method: str = "x402",  # noqa: ARG001
) -> dict[str, Any]:
    """
    Rent an x402-enabled service with automatic payment.

    Args:
        service_description: Description of the service needed.
        max_cost_usd: Maximum acceptable cost.
        payment_method: Payment method ("x402", "stripe", "simulated").

    Returns:
        Dict with service result and payment receipt.
    """
    service_id = str(uuid.uuid4())
    max_cost = max_cost_usd or settings.max_spend_per_action_usd

    logger.info("x402_service_rental", service_id=service_id, description=service_description[:100])

    # Discover matching services
    from qmesha.tools.x402_market_tools import call_mcp_with_metering, find_optimal_mcps

    services = await find_optimal_mcps(
        capability_needed=service_description,
        max_price_usd=max_cost,
        max_results=3,
    )

    if not services:
        return {
            "service_id": service_id,
            "status": "no_services_found",
            "description": service_description,
        }

    # Use the top-ranked service
    best_service = services[0]

    # Call with metering
    result = await call_mcp_with_metering(
        mcp_id=best_service["mcp_id"],
        tool_name=best_service.get("name", "default"),
        parameters={"task": service_description},
        caller_id="qmesha-orchestrator",
        max_cost_usd=max_cost,
    )

    return {
        "service_id": service_id,
        "status": result.get("status", "unknown"),
        "result": result.get("result"),
        "cost_usd": result.get("cost_usd", 0),
        "provider": best_service.get("provider"),
        "mcp_id": best_service["mcp_id"],
        "receipt": result.get("receipt"),
    }


async def rent_agent_inbox(
    agent_name: str,
    purpose: str = "general",
) -> dict[str, Any]:
    """
    Rent a dedicated AgentMail inbox for an agent.

    Args:
        agent_name: Name for the agent inbox.
        purpose: Purpose description for the inbox.

    Returns:
        Dict with inbox details.
    """
    from qmesha.tools.agentmail_tools import create_agent_inbox

    return await create_agent_inbox(
        agent_name=agent_name,
        metadata={"purpose": purpose, "rented_by": "qmesha-orchestrator"},
    )


async def rent_council(
    topic: str,
    council_size: int = 5,
    specializations: list[str] | None = None,
) -> dict[str, Any]:
    """
    Rent a temporary council of agents for deliberation.

    Args:
        topic: The topic to deliberate on.
        council_size: Number of agents in the council.
        specializations: Optional list of required specializations.

    Returns:
        Council deliberation result.
    """
    from qmesha.agents.meta_agent import AgentRole, QMeshaCouncil

    # Map specializations to roles
    roles = []
    if specializations:
        role_map = {
            "strategy": AgentRole.STRATEGIST,
            "risk": AgentRole.RISK_ANALYST,
            "market": AgentRole.MARKET_RESEARCHER,
            "technical": AgentRole.TECHNICAL_EVALUATOR,
            "ethics": AgentRole.ETHICS_REVIEWER,
            "financial": AgentRole.FINANCIAL_ANALYST,
        }
        for spec in specializations:
            for key, role in role_map.items():
                if key in spec.lower():
                    roles.append(role)
                    break

    if not roles:
        roles = list(AgentRole)[:council_size]

    council = QMeshaCouncil(roles=roles)
    return await council.deliberate(topic=topic)


# ═══════════════════════════════════════════════════════════════
# Internal Helpers
# ═══════════════════════════════════════════════════════════════


async def _discover_agents(
    # The pool is a static fixture, so the requested capability does not yet
    # filter it. Retained so the signature stays stable once it does.
    capability: str,  # noqa: ARG001
    agent_type: str | None = None,
) -> list[dict[str, Any]]:
    """Discover available agents from the marketplace."""
    # In production, this queries agent registries
    # For now, return simulated available agents
    agents = [
        {
            "id": f"agent-{uuid.uuid4().hex[:8]}",
            "name": "GeneralPurpose-1",
            "type": "general",
            "rating": 4.5,
            "price_usd": 0.02,
            "availability": True,
            "specializations": ["research", "analysis", "writing"],
        },
        {
            "id": f"agent-{uuid.uuid4().hex[:8]}",
            "name": "CodeExpert-1",
            "type": "technical",
            "rating": 4.8,
            "price_usd": 0.05,
            "availability": True,
            "specializations": ["coding", "debugging", "architecture"],
        },
        {
            "id": f"agent-{uuid.uuid4().hex[:8]}",
            "name": "DataAnalyst-1",
            "type": "analytical",
            "rating": 4.3,
            "price_usd": 0.03,
            "availability": True,
            "specializations": ["data", "statistics", "visualization"],
        },
    ]

    if agent_type:
        agents = [a for a in agents if a["type"] == agent_type]

    return agents


def _select_best_agent(
    agents: list[dict[str, Any]],
    max_cost: float,
) -> dict[str, Any]:
    """Select the best agent based on rating and price constraints."""
    affordable = [a for a in agents if a.get("price_usd", 0) <= max_cost]
    if not affordable:
        affordable = agents  # Fall back to all if none affordable

    # Sort by rating (descending)
    affordable.sort(key=lambda a: a.get("rating", 0), reverse=True)
    return affordable[0]


async def _delegate_to_agent(
    agent: dict[str, Any],
    task: str,
    # No remote call is made yet, so neither the conversation context nor the
    # timeout can influence the outcome. Both are kept in the signature so
    # callers do not change when delegation becomes real.
    context: list[dict[str, Any]] | None,  # noqa: ARG001
    timeout: float,  # noqa: ARG001
) -> dict[str, Any]:
    """Delegate a task to the selected agent."""
    # In production, this would call the agent's API endpoint
    # For now, simulate execution
    return {
        "output": f"Task completed by {agent['name']}: {task[:100]}",
        "confidence": 0.85,
        "sources": [],
    }
