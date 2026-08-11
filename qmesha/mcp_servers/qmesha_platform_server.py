"""
QMesha Platform MCP Server — Rich external API for agent integration.

Exposes the full QMesha platform capabilities via the Model Context Protocol,
allowing external agents to:
- Discover and invoke MCP tools with metering
- Create agent inboxes and send messages
- Create/query the Obsidian Wiki knowledge graph
- Source and evaluate VC deals
- Negotiate terms and manage escrow
- Create subscription intents
- Deliberate via QMeshaCouncil

Runs as a standalone FastAPI server with MCP-compatible endpoints.
"""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import structlog
import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from qmesha.config import settings

logger = structlog.get_logger(__name__)


# ═══════════════════════════════════════════════════════════════
# Authentication
# ═══════════════════════════════════════════════════════════════


async def require_api_key(
    x_qmesha_key: str | None = Header(default=None, alias="X-QMesha-Key"),
) -> None:
    """
    Authenticate a request against the configured shared secret.

    Endpoints on this server can spend money and run arbitrary orchestration, so
    they are not safe to expose anonymously. When no key is configured the server
    refuses requests rather than serving them openly, unless the operator has
    explicitly opted into unauthenticated mode for local development.

    Comparison uses a constant-time function so that a caller cannot recover the
    key by timing responses.
    """
    if settings.mcp_api_key:
        if x_qmesha_key is None or not secrets.compare_digest(x_qmesha_key, settings.mcp_api_key):
            raise HTTPException(status_code=401, detail="Invalid or missing API key")
        return

    if settings.mcp_allow_unauthenticated:
        return

    raise HTTPException(
        status_code=503,
        detail=(
            "Server is not configured for authenticated access. Set "
            "QMESHA_MCP_API_KEY, or QMESHA_MCP_ALLOW_UNAUTHENTICATED=true for "
            "local development only."
        ),
    )


# ═══════════════════════════════════════════════════════════════
# Request/Response Models
# ═══════════════════════════════════════════════════════════════


class ToolCallRequest(BaseModel):
    """MCP tool call request."""

    tool_name: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    caller_id: str = "external-agent"
    max_cost_usd: float | None = None


class ToolCallResponse(BaseModel):
    """MCP tool call response."""

    status: str
    result: Any = None
    cost_usd: float = 0.0
    error: str | None = None


class ToolDefinition(BaseModel):
    """MCP tool definition."""

    name: str
    description: str
    parameters: dict[str, Any]
    price_per_call_usd: float = 0.0
    category: str = "general"


# ═══════════════════════════════════════════════════════════════
# Tool Registry
# ═══════════════════════════════════════════════════════════════


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "find_optimal_mcps",
        "description": "Search across MCP marketplaces for tools matching a capability need.",
        "parameters": {
            "type": "object",
            "properties": {
                "capability_needed": {"type": "string", "description": "What capability you need"},
                "max_results": {"type": "integer", "default": 10},
                "max_price_usd": {"type": "number", "description": "Price ceiling per call"},
            },
            "required": ["capability_needed"],
        },
        "price_per_call_usd": 0.001,
        "category": "discovery",
    },
    {
        "name": "call_mcp_with_metering",
        "description": "Invoke an MCP tool with automatic metering and x402 payment.",
        "parameters": {
            "type": "object",
            "properties": {
                "mcp_id": {"type": "string"},
                "tool_name": {"type": "string"},
                "parameters": {"type": "object"},
            },
            "required": ["mcp_id", "tool_name", "parameters"],
        },
        "price_per_call_usd": 0.01,
        "category": "execution",
    },
    {
        "name": "create_agent_inbox",
        "description": "Create a new AgentMail inbox for agent-to-agent communication.",
        "parameters": {
            "type": "object",
            "properties": {
                "agent_name": {"type": "string"},
                "domain": {"type": "string", "default": "qmesha.agentmail.to"},
            },
            "required": ["agent_name"],
        },
        "price_per_call_usd": 0.0,
        "category": "communication",
    },
    {
        "name": "send_agent_message",
        "description": "Send a message between agents via AgentMail.",
        "parameters": {
            "type": "object",
            "properties": {
                "to_address": {"type": "string"},
                "subject": {"type": "string"},
                "body": {"type": "string"},
                "from_agent": {"type": "string", "default": "external"},
            },
            "required": ["to_address", "subject", "body"],
        },
        "price_per_call_usd": 0.0,
        "category": "communication",
    },
    {
        "name": "create_wiki_page",
        "description": "Create a page in the QMesha Obsidian Wiki knowledge graph.",
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "content": {"type": "string"},
                "folder": {"type": "string", "default": ""},
                "tags": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["title", "content"],
        },
        "price_per_call_usd": 0.0,
        "category": "memory",
    },
    {
        "name": "query_wiki_graph",
        "description": "Search the Obsidian Wiki knowledge graph.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "max_results": {"type": "integer", "default": 10},
                "folder_filter": {"type": "string"},
            },
            "required": ["query"],
        },
        "price_per_call_usd": 0.001,
        "category": "memory",
    },
    {
        "name": "source_agentic_deals",
        "description": "Source investment deals from the agentic VC pipeline.",
        "parameters": {
            "type": "object",
            "properties": {
                "criteria": {"type": "string"},
                "max_results": {"type": "integer", "default": 10},
                "sectors": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["criteria"],
        },
        "price_per_call_usd": 0.01,
        "category": "vc",
    },
    {
        "name": "negotiate_terms",
        "description": "Negotiate investment terms for a deal.",
        "parameters": {
            "type": "object",
            "properties": {
                "deal_id": {"type": "string"},
                "proposed_terms": {"type": "object"},
            },
            "required": ["deal_id", "proposed_terms"],
        },
        "price_per_call_usd": 0.01,
        "category": "vc",
    },
    {
        "name": "create_subscription_intent",
        "description": "Create a subscription for QMesha platform access.",
        "parameters": {
            "type": "object",
            "properties": {
                "user_id": {"type": "string"},
                "plan_id": {"type": "string", "enum": ["free", "pro", "enterprise"]},
                "payment_method": {"type": "string", "default": "stripe"},
            },
            "required": ["user_id", "plan_id"],
        },
        "price_per_call_usd": 0.0,
        "category": "billing",
    },
    {
        "name": "deliberate",
        "description": "Convene the QMeshaCouncil for multi-agent deliberation on a topic.",
        "parameters": {
            "type": "object",
            "properties": {
                "topic": {"type": "string"},
                "council_size": {"type": "integer", "default": 5},
            },
            "required": ["topic"],
        },
        "price_per_call_usd": 0.05,
        "category": "governance",
    },
]


# ═══════════════════════════════════════════════════════════════
# Tool Dispatcher
# ═══════════════════════════════════════════════════════════════


async def dispatch_tool_call(tool_name: str, parameters: dict[str, Any]) -> Any:
    """Route a tool call to the appropriate implementation."""

    if tool_name == "find_optimal_mcps":
        from qmesha.tools.x402_market_tools import find_optimal_mcps

        return await find_optimal_mcps(**parameters)

    if tool_name == "call_mcp_with_metering":
        from qmesha.tools.x402_market_tools import call_mcp_with_metering

        return await call_mcp_with_metering(**parameters)

    if tool_name == "create_agent_inbox":
        from qmesha.tools.agentmail_tools import create_agent_inbox

        return await create_agent_inbox(**parameters)

    if tool_name == "send_agent_message":
        from qmesha.tools.agentmail_tools import send_agent_message

        return await send_agent_message(**parameters)

    if tool_name == "create_wiki_page":
        from qmesha.tools.obsidian_wiki_tools import create_wiki_page

        return await create_wiki_page(**parameters)

    if tool_name == "query_wiki_graph":
        from qmesha.tools.obsidian_wiki_tools import query_wiki_graph

        return await query_wiki_graph(**parameters)

    if tool_name == "source_agentic_deals":
        from qmesha.vc_layer.agentic_vc_tools import source_deals

        return await source_deals(**parameters)

    if tool_name == "negotiate_terms":
        from qmesha.vc_layer.agentic_vc_tools import negotiate_terms

        return await negotiate_terms(**parameters)

    if tool_name == "create_subscription_intent":
        from qmesha.tools.subscription_tools import create_subscription_intent

        return await create_subscription_intent(**parameters)

    if tool_name == "deliberate":
        from qmesha.agents.meta_agent import QMeshaCouncil

        council = QMeshaCouncil()
        return await council.deliberate(topic=parameters.get("topic", ""))

    raise ValueError(f"Unknown tool: {tool_name}")


# ═══════════════════════════════════════════════════════════════
# FastAPI Application
# ═══════════════════════════════════════════════════════════════


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Application lifespan manager."""
    logger.info(
        "mcp_server_starting",
        host=settings.mcp_server_host,
        port=settings.mcp_server_port,
        authenticated=bool(settings.mcp_api_key),
        cors_origins=len(settings.mcp_cors_allow_origins),
    )
    if not settings.mcp_api_key and settings.mcp_allow_unauthenticated:
        logger.warning(
            "mcp_server_unauthenticated",
            detail=(
                "Serving without an API key. Endpoints that spend money are "
                "exposed to anyone who can reach this port."
            ),
        )
    yield
    logger.info("mcp_server_shutdown")


app = FastAPI(
    title="QMesha Platform MCP Server",
    description="Model Context Protocol server for the QMesha agentic platform",
    version="1.0.0",
    lifespan=lifespan,
)

# Only register CORS when origins are configured. A wildcard origin combined with
# credentials is rejected by browsers and, where honoured, would allow any site to
# drive these paid endpoints on a user's behalf, so it is never used here.
if settings.mcp_cors_allow_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.mcp_cors_allow_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", "X-QMesha-Key"],
    )


# ── Endpoints ─────────────────────────────────────────────────


@app.get("/health")
async def health() -> dict[str, Any]:
    """Health check. Deliberately unauthenticated so container probes work."""
    return {"status": "healthy", "version": settings.version}


@app.get("/tools", dependencies=[Depends(require_api_key)])
async def list_tools() -> list[dict[str, Any]]:
    """List all available MCP tools."""
    return TOOL_DEFINITIONS


@app.get("/tools/{tool_name}", dependencies=[Depends(require_api_key)])
async def get_tool(tool_name: str) -> dict[str, Any]:
    """Get details for a specific tool."""
    for tool in TOOL_DEFINITIONS:
        if tool["name"] == tool_name:
            return tool
    raise HTTPException(status_code=404, detail=f"Tool not found: {tool_name}")


@app.post(
    "/tools/call",
    response_model=ToolCallResponse,
    dependencies=[Depends(require_api_key)],
)
async def call_tool(request: ToolCallRequest) -> ToolCallResponse:
    """
    Invoke an MCP tool.

    This is the primary endpoint for external agents to interact with the QMesha
    platform. Priced calls are metered through the policy engine, so an external
    caller is subject to the same per-action and cumulative spend limits as an
    internal one rather than being able to bypass them over HTTP.
    """
    logger.info(
        "tool_call_received",
        tool=request.tool_name,
        caller=request.caller_id,
    )

    tool_def = next((t for t in TOOL_DEFINITIONS if t["name"] == request.tool_name), None)
    if not tool_def:
        return ToolCallResponse(
            status="error",
            error=f"Unknown tool: {request.tool_name}",
        )

    cost = float(tool_def.get("price_per_call_usd", 0) or 0)
    if request.max_cost_usd is not None and cost > request.max_cost_usd:
        return ToolCallResponse(
            status="error",
            error=f"Tool cost ${cost} exceeds max ${request.max_cost_usd}",
            cost_usd=cost,
        )

    # Record the spend before doing the work, so that a caller cannot exceed its
    # budget by issuing many concurrent requests that each check a stale total.
    if cost > 0:
        from qmesha.tools.commerce_tools import BudgetExceededError, meter_usage

        try:
            await meter_usage(
                service_id=f"platform.{request.tool_name}",
                units=1,
                unit_cost_usd=cost,
                caller_id=request.caller_id,
                metadata={"transport": "http", "tool": request.tool_name},
            )
        except BudgetExceededError as exc:
            logger.warning(
                "tool_call_denied_by_policy",
                tool=request.tool_name,
                caller=request.caller_id,
                cost_usd=cost,
            )
            return ToolCallResponse(status="error", error=str(exc), cost_usd=0)

    try:
        result = await dispatch_tool_call(request.tool_name, request.parameters)
        return ToolCallResponse(status="success", result=result, cost_usd=cost)
    except TypeError as exc:
        # Almost always a malformed `parameters` object rather than a server fault.
        logger.warning("tool_call_bad_parameters", tool=request.tool_name, error=str(exc))
        return ToolCallResponse(status="error", error=f"Invalid parameters: {exc}", cost_usd=cost)
    except Exception as exc:  # noqa: BLE001 - tool bodies are arbitrary
        logger.error("tool_call_failed", tool=request.tool_name, error=str(exc))
        return ToolCallResponse(status="error", error=str(exc), cost_usd=cost)


@app.post("/orchestrate", dependencies=[Depends(require_api_key)])
async def orchestrate(request: Request) -> dict[str, Any]:
    """
    Submit a goal to the QMesha orchestrator.

    This provides full orchestration capabilities to external agents.
    """
    try:
        body = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Body must be JSON") from exc

    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Body must be a JSON object")

    goal = body.get("goal", "")
    context = body.get("context", {})

    if not goal or not isinstance(goal, str):
        raise HTTPException(status_code=400, detail="Goal is required")
    if not isinstance(context, dict):
        raise HTTPException(status_code=400, detail="Context must be an object")

    from qmesha.orchestrator import QMeshaOrchestrator

    orchestrator = QMeshaOrchestrator()
    return await orchestrator.handle_goal(goal=goal, context=context)


# ═══════════════════════════════════════════════════════════════
# Entry Point
# ═══════════════════════════════════════════════════════════════


def main() -> None:
    """Run the MCP server."""
    uvicorn.run(
        "qmesha.mcp_servers.qmesha_platform_server:app",
        host=settings.mcp_server_host,
        port=settings.mcp_server_port,
        reload=settings.debug,
        log_level=settings.log_level.lower(),
    )


if __name__ == "__main__":
    main()
