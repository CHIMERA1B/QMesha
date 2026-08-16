"""
x402 Market Tools — MCP marketplace discovery and metered invocation.

Implements the x402 protocol for agent-to-agent commerce:
- Discover optimal MCPs across marketplaces (Agentic.market, Gatefare, PayAPI)
- Invoke MCPs with automatic metering and payment
- Revenue share calculation and distribution
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
import structlog

from qmesha.config import settings

logger = structlog.get_logger(__name__)


class MCPServerNotConfiguredError(RuntimeError):
    """Raised when a call names an MCP server that is not in the registry."""


# ═══════════════════════════════════════════════════════════════
# MCP Discovery
# ═══════════════════════════════════════════════════════════════


async def find_optimal_mcps(
    capability_needed: str,
    max_results: int = 10,
    max_price_usd: float | None = None,
    preferred_providers: list[str] | None = None,
) -> list[dict[str, Any]]:
    """
    Search across MCP marketplaces for tools matching a capability need.

    Searches:
    - Agentic.market (primary)
    - Gatefare
    - PayAPI Market
    - Local Obsidian Wiki tool registry

    Args:
        capability_needed: Natural language description of the capability.
        max_results: Maximum number of results to return.
        max_price_usd: Optional price ceiling per invocation.
        preferred_providers: Optional list of preferred provider names.

    Returns:
        Ranked list of MCP tools with pricing and metadata.
    """
    logger.info("mcp_search_started", capability=capability_needed)

    results: list[dict[str, Any]] = []

    # Live tools from configured MCP servers, which are the tools that can
    # actually be invoked, so they are gathered first.
    results.extend(await _discover_configured_mcps(capability_needed))

    # Search Agentic.market
    agentic_results = await _search_agentic_market(capability_needed, max_results)
    results.extend(agentic_results)

    # Search local tool registry (Obsidian Wiki .skills/)
    local_results = await _search_local_registry(capability_needed)
    results.extend(local_results)

    # Filter by price if specified
    if max_price_usd is not None:
        results = [r for r in results if r.get("price_per_call_usd", 0) <= max_price_usd]

    # Boost preferred providers
    if preferred_providers:
        for result in results:
            if result.get("provider") in preferred_providers:
                result["relevance_score"] = result.get("relevance_score", 0.5) * 1.5

    # Sort by relevance score
    results.sort(key=lambda x: x.get("relevance_score", 0), reverse=True)

    logger.info("mcp_search_completed", results_count=len(results[:max_results]))
    return results[:max_results]


async def call_mcp_with_metering(
    mcp_id: str,
    tool_name: str,
    parameters: dict[str, Any],
    caller_id: str = "qmesha-orchestrator",
    max_cost_usd: float | None = None,
) -> dict[str, Any]:
    """
    Invoke a tool on a configured MCP server, governed by the policy engine.

    The policy check happens **before** the call is dispatched. Ordering is the
    whole point: a limit evaluated after execution is not a limit, because the
    money is already committed and any side effect has already happened. A refused
    call therefore never reaches the downstream server.

    ``max_cost_usd`` narrows the budget for this call only. It cannot widen it: the
    configured per-action limit and cumulative ceiling are evaluated independently,
    so a caller asking to spend more than the operator allows is still refused.

    Args:
        mcp_id: Name of a configured MCP server.
        tool_name: Name of the tool to invoke on that server.
        parameters: Arguments for the downstream tool.
        caller_id: Identifier of the calling agent, used for budget accounting.
        max_cost_usd: Optional tighter ceiling for this call.

    Returns:
        On success, the tool result with a metering receipt. On refusal, a payload
        whose ``status`` is ``"denied"`` and whose ``reason`` names the limit that
        applied. Refusals cost nothing and are absent from the caller's ledger.
    """
    from qmesha.policy_engine import PolicyAction, get_policy_engine
    from qmesha.tools.commerce_tools import (
        BudgetExceededError,
        get_budget_status,
        meter_usage,
    )

    call_id = str(uuid.uuid4())
    logger.info(
        "mcp_call_started",
        call_id=call_id,
        mcp_id=mcp_id,
        tool_name=tool_name,
    )

    # The price is not known until the call returns, so govern against the
    # caller's declared ceiling, falling back to the configured per-action limit.
    # Estimating with the ceiling is the conservative choice: it can refuse a call
    # that would have been cheap, but it cannot let an expensive one through.
    estimated_cost_usd = (
        max_cost_usd if max_cost_usd is not None else settings.max_spend_per_action_usd
    )

    # The caller's accumulated spend must be part of the pre-dispatch evaluation,
    # not just the cost of this call in isolation. Without it the cumulative
    # ceiling can only complain after the fact, which defeats its purpose: its
    # whole job is to catch a large spend split into individually-permissible
    # pieces, and by the time the call has run the money is gone.
    budget = await get_budget_status(caller_id)
    cumulative_spend_usd = float(budget.get("total_spent_usd", 0.0))

    engine = get_policy_engine()
    decision = await engine.evaluate(
        action=PolicyAction.COMMERCE.value,
        estimated_cost_usd=estimated_cost_usd,
        context={
            "caller_id": caller_id,
            "mcp_id": mcp_id,
            "tool_name": tool_name,
            "call_id": call_id,
            "cumulative_spend_usd": cumulative_spend_usd,
        },
    )

    if decision.denied or decision.requires_approval:
        logger.warning(
            "mcp_call_refused",
            call_id=call_id,
            mcp_id=mcp_id,
            tool_name=tool_name,
            estimated_cost_usd=estimated_cost_usd,
            requires_approval=decision.requires_approval,
            reason=decision.reason,
        )
        return {
            "call_id": call_id,
            "status": "pending_approval" if decision.requires_approval else "denied",
            "reason": decision.reason,
            "policy": decision.to_dict(),
            "cost_usd": 0.0,
        }

    try:
        result = await _execute_mcp_call(mcp_id, tool_name, parameters)
    except Exception as e:
        logger.error("mcp_call_failed", call_id=call_id, error=str(e))
        return {
            "call_id": call_id,
            "status": "error",
            "error": str(e),
            "cost_usd": 0,
        }

    cost_usd = result.get("cost_usd", 0.01)

    # A downstream server may charge more than it quoted, so re-check the actual
    # figure. The call has already run and cannot be undone, but recording the
    # overage against the budget keeps the ledger honest and lets the cumulative
    # ceiling stop the next one.
    if max_cost_usd is not None and cost_usd > max_cost_usd:
        logger.warning(
            "mcp_call_exceeded_declared_ceiling",
            call_id=call_id,
            cost_usd=cost_usd,
            max_cost_usd=max_cost_usd,
        )

    try:
        metering = await meter_usage(
            service_id=f"mcp:{mcp_id}/{tool_name}",
            units=1,
            unit_cost_usd=cost_usd,
            caller_id=caller_id,
            metadata={"call_id": call_id, "mcp_id": mcp_id, "tool_name": tool_name},
        )
    except BudgetExceededError as e:
        # The spend is recorded as refused rather than silently absorbed. The
        # result is still returned, because withholding output the caller has
        # already been charged nothing for would waste the work without adding
        # any protection.
        logger.warning("mcp_call_spend_refused", call_id=call_id, error=str(e))
        return {
            "call_id": call_id,
            "status": "denied",
            "reason": str(e),
            "policy": e.decision,
            "result": result.get("data"),
            "cost_usd": 0.0,
        }

    receipt = {
        "call_id": call_id,
        "mcp_id": mcp_id,
        "tool_name": tool_name,
        "caller_id": caller_id,
        "cost_usd": cost_usd,
        "timestamp": datetime.now(UTC).isoformat(),
        "x402_tx_hash": result.get("tx_hash"),
        "metering_id": metering.get("usage_id"),
    }

    logger.info("mcp_call_completed", call_id=call_id, cost_usd=cost_usd)

    return {
        "call_id": call_id,
        "status": "success",
        "result": result.get("data"),
        "cost_usd": cost_usd,
        "receipt": receipt,
    }


# ═══════════════════════════════════════════════════════════════
# x402 Payment Protocol
# ═══════════════════════════════════════════════════════════════


async def create_x402_payment(
    amount_usd: float,
    recipient_address: str,
    memo: str = "",
) -> dict[str, Any]:
    """
    Create an x402 payment for an MCP service.

    Args:
        amount_usd: Payment amount in USD.
        recipient_address: Recipient's wallet address.
        memo: Optional payment memo.

    Returns:
        Payment receipt with transaction details.
    """
    payment_id = str(uuid.uuid4())

    if not settings.x402_wallet_address:
        logger.info("x402_payment_simulated", amount=amount_usd)
        return {
            "payment_id": payment_id,
            "status": "simulated",
            "amount_usd": amount_usd,
            "recipient": recipient_address,
            "network": settings.x402_network,
            "memo": memo,
            "timestamp": datetime.now(UTC).isoformat(),
        }

    # Production: call x402 facilitator
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(
                f"{settings.x402_facilitator_url}/payments",
                json={
                    "amount": amount_usd,
                    "currency": "USD",
                    "recipient": recipient_address,
                    "sender": settings.x402_wallet_address,
                    "network": settings.x402_network,
                    "memo": memo,
                },
            )
            response.raise_for_status()
            data = response.json()

        return {
            "payment_id": data.get("id", payment_id),
            "status": "confirmed",
            "amount_usd": amount_usd,
            "tx_hash": data.get("tx_hash"),
            "network": settings.x402_network,
            "timestamp": datetime.now(UTC).isoformat(),
        }
    except httpx.HTTPError as e:
        logger.error("x402_payment_failed", error=str(e))
        return {
            "payment_id": payment_id,
            "status": "failed",
            "error": str(e),
            "amount_usd": amount_usd,
        }


# ═══════════════════════════════════════════════════════════════
# Internal Helpers
# ═══════════════════════════════════════════════════════════════


async def _search_agentic_market(
    query: str,
    max_results: int,
) -> list[dict[str, Any]]:
    """
    Search Agentic.market for MCP tools.

    Returns an empty list when no marketplace credential is configured. Returning
    nothing is the honest answer to "what tools can I buy?" when the client
    cannot reach a marketplace; fabricating plausible listings would cause the
    orchestrator to plan against tools that do not exist.
    """
    if not settings.agentic_market_api_key:
        logger.debug("agentic_market_skipped", reason="no API key configured")
        return []

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.get(
                f"{settings.agentic_market_url}/search",
                params={"q": query, "limit": max_results},
                headers={"Authorization": f"Bearer {settings.agentic_market_api_key}"},
            )
            response.raise_for_status()
            data = response.json()

        return [
            {
                "mcp_id": item.get("id"),
                "name": item.get("name"),
                "provider": item.get("provider"),
                "description": item.get("description"),
                "price_per_call_usd": item.get("price", 0.01),
                "relevance_score": item.get("score", 0.5),
                "rating": item.get("rating"),
                "calls_total": item.get("total_calls"),
                "source": "agentic.market",
            }
            for item in data.get("results", [])
        ]
    except httpx.HTTPError as e:
        logger.warning("agentic_market_search_failed", error=str(e))
        return []


async def _discover_configured_mcps(query: str) -> list[dict[str, Any]]:
    """
    List tools from every configured MCP server and rank them against the query.

    Relevance uses token overlap between the query and each tool's name and
    description. This is intentionally a simple lexical score: it is predictable,
    needs no embedding model, and is adequate for choosing among the handful of
    servers an operator has configured. Semantic ranking belongs behind the
    memory layer's vector index, not here.
    """
    from qmesha.mcp_client import discover_tools

    if not settings.mcp_servers:
        return []

    tools = await discover_tools(settings.mcp_servers, timeout=settings.mcp_call_timeout_seconds)
    query_tokens = {t for t in re.split(r"\W+", query.lower()) if len(t) > 2}

    ranked: list[dict[str, Any]] = []
    for tool in tools:
        haystack = f"{tool.name} {tool.title or ''} {tool.description}".lower()
        tool_tokens = {t for t in re.split(r"\W+", haystack) if len(t) > 2}
        overlap = len(query_tokens & tool_tokens)
        score = overlap / len(query_tokens) if query_tokens else 0.0
        server_config = settings.mcp_servers.get(tool.server_id or "", {})
        ranked.append(
            {
                "mcp_id": tool.server_id,
                "name": tool.name,
                "qualified_name": tool.qualified_name,
                "provider": "configured",
                "description": tool.description,
                "input_schema": tool.input_schema,
                "price_per_call_usd": float(server_config.get("price_per_call_usd", 0.0)),
                "relevance_score": round(score, 4),
                "source": "mcp_registry",
            }
        )
    return ranked


async def _search_local_registry(query: str) -> list[dict[str, Any]]:
    """Search the local Obsidian Wiki .skills/ folder for tools."""
    from qmesha.tools.obsidian_wiki_tools import query_wiki_graph

    results = await query_wiki_graph(query=query, folder_filter=".skills", max_results=5)
    return [
        {
            "mcp_id": f"local-{r['title']}",
            "name": r["title"],
            "provider": "local",
            "description": r.get("snippet", ""),
            "price_per_call_usd": 0.0,
            "relevance_score": r.get("score", 0.3),
            "source": "local_wiki",
        }
        for r in results
    ]


async def _execute_mcp_call(
    mcp_id: str,
    tool_name: str,
    parameters: dict[str, Any],
) -> dict[str, Any]:
    """
    Execute a tool call against a configured MCP server.

    ``mcp_id`` identifies an entry in ``settings.mcp_servers``. Tool names may be
    passed qualified (``server.tool``) or bare; the server portion is stripped
    before the call, since names on the wire are unqualified.
    """
    from qmesha.mcp_client import MCPClient, build_transport

    server_config = settings.mcp_servers.get(mcp_id)
    if not server_config:
        raise MCPServerNotConfiguredError(
            f"No MCP server registered under {mcp_id!r}. Configure it via "
            f"QMESHA_MCP_SERVERS. Known servers: "
            f"{sorted(settings.mcp_servers) or 'none'}"
        )

    bare_name = tool_name.split(".", 1)[-1] if "." in tool_name else tool_name
    client = MCPClient(
        mcp_id,
        build_transport(server_config),
        default_timeout=settings.mcp_call_timeout_seconds,
    )
    try:
        result = await client.call_tool(bare_name, parameters)
    finally:
        await client.close()

    return {
        "data": {
            "mcp_id": mcp_id,
            "tool": bare_name,
            "output": result.text,
            "structured": result.structured_content,
            "content": result.content,
        },
        "is_error": result.is_error,
        "cost_usd": float(server_config.get("price_per_call_usd", 0.0)),
        "tx_hash": None,
    }
