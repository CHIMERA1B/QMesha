"""
Tests for the QMesha Platform MCP Server.

The endpoints here spend money and run arbitrary orchestration, so the security
properties are treated as behaviour to be verified rather than configuration to
be trusted: authentication is required, a wrong key is rejected, priced calls are
metered through the policy engine, and the wildcard CORS policy that would let
any website drive these endpoints is absent.
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from qmesha.mcp_servers import qmesha_platform_server as server
from qmesha.mcp_servers.qmesha_platform_server import app

API_KEY = "test-key-not-a-real-secret"
AUTH = {"X-QMesha-Key": API_KEY}


@pytest.fixture
def configured_key(monkeypatch: pytest.MonkeyPatch) -> str:
    """Configure a known API key for the duration of a test."""
    monkeypatch.setattr(server.settings, "mcp_api_key", API_KEY)
    monkeypatch.setattr(server.settings, "mcp_allow_unauthenticated", False)
    return API_KEY


@pytest.fixture
async def client(configured_key: str):
    """An authenticated client, which is the normal operating mode."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", headers=AUTH) as ac:
        yield ac


@pytest.fixture
async def anonymous_client(configured_key: str):
    """A client with no credentials, for asserting that access is refused."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


class TestHealthEndpoint:
    @pytest.mark.asyncio
    async def test_health_is_public(self, anonymous_client):
        """
        Health must stay reachable without credentials.

        Container orchestrators probe it before any secret is available.
        """
        response = await anonymous_client.get("/health")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "healthy"
        assert "version" in data


class TestAuthentication:
    @pytest.mark.asyncio
    async def test_missing_key_is_rejected(self, anonymous_client):
        for path in ("/tools", "/tools/find_optimal_mcps"):
            assert (await anonymous_client.get(path)).status_code == 401

    @pytest.mark.asyncio
    async def test_wrong_key_is_rejected(self, configured_key):
        transport = ASGITransport(app=app)
        async with AsyncClient(
            transport=transport,
            base_url="http://test",
            headers={"X-QMesha-Key": "wrong-key"},
        ) as ac:
            assert (await ac.get("/tools")).status_code == 401

    @pytest.mark.asyncio
    async def test_paid_endpoints_require_authentication(self, anonymous_client):
        """The endpoints that can spend money must not be anonymous."""
        call = await anonymous_client.post(
            "/tools/call", json={"tool_name": "deliberate", "parameters": {}}
        )
        orchestrate = await anonymous_client.post("/orchestrate", json={"goal": "spend my money"})
        assert call.status_code == 401
        assert orchestrate.status_code == 401

    @pytest.mark.asyncio
    async def test_unconfigured_server_refuses_rather_than_opening_up(self, monkeypatch):
        """
        With no key and no explicit opt-in, the server must refuse.

        Failing closed matters here: the alternative is a deployment that
        silently exposes paid endpoints because a variable was forgotten.
        """
        monkeypatch.setattr(server.settings, "mcp_api_key", None)
        monkeypatch.setattr(server.settings, "mcp_allow_unauthenticated", False)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            response = await ac.get("/tools")
        assert response.status_code == 503
        assert "not configured" in response.json()["detail"]

    @pytest.mark.asyncio
    async def test_explicit_opt_in_allows_anonymous_access(self, monkeypatch):
        """Local development remains possible, but only deliberately."""
        monkeypatch.setattr(server.settings, "mcp_api_key", None)
        monkeypatch.setattr(server.settings, "mcp_allow_unauthenticated", True)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            assert (await ac.get("/tools")).status_code == 200


class TestCorsPolicy:
    def test_no_wildcard_origin_with_credentials(self):
        """
        A wildcard origin plus credentials would let any site call these
        endpoints on behalf of a logged-in user. Browsers reject the combination
        outright, and it must not be present in the middleware stack.
        """
        for middleware in app.user_middleware:
            options = getattr(middleware, "kwargs", {}) or {}
            if "allow_origins" in options:
                assert "*" not in options["allow_origins"]


class TestToolsEndpoint:
    @pytest.mark.asyncio
    async def test_list_tools(self, client):
        response = await client.get("/tools")
        assert response.status_code == 200
        tools = response.json()
        assert isinstance(tools, list)
        assert len(tools) > 0
        assert {"name", "description", "parameters"} <= set(tools[0])

    @pytest.mark.asyncio
    async def test_get_specific_tool(self, client):
        response = await client.get("/tools/find_optimal_mcps")
        assert response.status_code == 200
        assert response.json()["name"] == "find_optimal_mcps"

    @pytest.mark.asyncio
    async def test_get_nonexistent_tool(self, client):
        assert (await client.get("/tools/nonexistent_tool")).status_code == 404


class TestToolCallEndpoint:
    @pytest.mark.asyncio
    async def test_free_tool_call_succeeds(self, client):
        """
        A zero-priced discovery call needs no configured MCP servers to succeed;
        with none registered it simply finds nothing.
        """
        response = await client.post(
            "/tools/call",
            json={
                "tool_name": "find_optimal_mcps",
                "parameters": {"capability_needed": "image generation"},
                "caller_id": "test-agent",
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "success"
        assert data["cost_usd"] >= 0

    @pytest.mark.asyncio
    async def test_unknown_tool_is_reported_as_an_error(self, client):
        response = await client.post(
            "/tools/call", json={"tool_name": "nonexistent_tool", "parameters": {}}
        )
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "error"
        assert "Unknown tool" in data["error"]

    @pytest.mark.asyncio
    async def test_cost_limit_is_enforced_before_execution(self, client):
        response = await client.post(
            "/tools/call",
            json={
                "tool_name": "deliberate",
                "parameters": {"topic": "test"},
                "max_cost_usd": 0.001,
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "error"
        assert "exceeds" in data["error"]

    @pytest.mark.asyncio
    async def test_priced_call_is_metered(self, client):
        """
        A priced call must appear in the caller's ledger.

        Without this the HTTP surface would be a way to spend money that the
        policy engine never sees.
        """
        from qmesha.tools.commerce_tools import get_budget_status

        await client.post(
            "/tools/call",
            json={
                "tool_name": "query_wiki_graph",
                "parameters": {"query": "anything"},
                "caller_id": "metered-agent",
            },
        )
        status = await get_budget_status("metered-agent")
        assert status["total_spent_usd"] > 0

    @pytest.mark.asyncio
    async def test_policy_denial_blocks_the_call(self, client, monkeypatch):
        """An over-limit call must be refused rather than executed."""
        from qmesha.policy_engine import PolicyRule, get_policy_engine

        engine = get_policy_engine()
        engine._rules.append(
            PolicyRule(rule_id="test-deny", action="*", condition="max_cost", threshold=0.0001)
        )

        response = await client.post(
            "/tools/call",
            json={
                "tool_name": "deliberate",
                "parameters": {"topic": "should never run"},
                "caller_id": "denied-agent",
            },
        )
        data = response.json()
        assert data["status"] == "error"
        assert data["cost_usd"] == 0

    @pytest.mark.asyncio
    async def test_malformed_parameters_yield_a_client_error(self, client):
        """
        A bad parameter object is the caller's mistake, and should be reported as
        such rather than surfacing as an opaque server failure.
        """
        response = await client.post(
            "/tools/call",
            json={
                "tool_name": "query_wiki_graph",
                "parameters": {"not_a_real_argument": True},
                "caller_id": "sloppy-agent",
            },
        )
        data = response.json()
        assert data["status"] == "error"
        assert "Invalid parameters" in data["error"]


class TestOrchestrateEndpoint:
    @pytest.mark.asyncio
    async def test_orchestrate_goal(self, client):
        response = await client.post("/orchestrate", json={"goal": "Research AI safety trends"})
        assert response.status_code == 200
        data = response.json()
        assert "goal_id" in data
        assert "status" in data

    @pytest.mark.asyncio
    async def test_empty_goal_is_rejected(self, client):
        response = await client.post("/orchestrate", json={"goal": ""})
        assert response.status_code == 400

    @pytest.mark.asyncio
    async def test_non_string_goal_is_rejected(self, client):
        response = await client.post("/orchestrate", json={"goal": {"nested": "object"}})
        assert response.status_code == 400

    @pytest.mark.asyncio
    async def test_non_object_body_is_rejected(self, client):
        response = await client.post("/orchestrate", json=["not", "an", "object"])
        assert response.status_code == 400

    @pytest.mark.asyncio
    async def test_non_object_context_is_rejected(self, client):
        response = await client.post(
            "/orchestrate", json={"goal": "valid goal", "context": "not an object"}
        )
        assert response.status_code == 400
