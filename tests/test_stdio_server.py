"""
Tests for the stdio MCP server.

Two layers here. Most tests drive :meth:`StdioMCPServer.handle_message` directly,
which is fast and lets protocol edge cases be asserted precisely. The final class
launches the server as a real subprocess and drives it with QMesha's own MCP
client, which is what actually proves the two halves interoperate over pipes.
"""

from __future__ import annotations

import asyncio
import json
import sys
from typing import Any

import pytest

from qmesha.mcp_servers.stdio_server import (
    ERROR_INVALID_PARAMS,
    ERROR_INVALID_REQUEST,
    ERROR_METHOD_NOT_FOUND,
    ERROR_PARSE,
    PROTOCOL_VERSION,
    RateLimiter,
    StdioMCPServer,
    _tool_result,
    _tool_to_mcp,
    _validate_against_schema,
)

MODERN_META = {
    "_meta": {
        "io.modelcontextprotocol/protocolVersion": PROTOCOL_VERSION,
        "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1.0"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }
}


def request(method: str, params: dict[str, Any] | None = None, id_: Any = 1) -> dict[str, Any]:
    """Build a modern JSON-RPC request carrying the required metadata."""
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": id_, "method": method}
    merged = dict(MODERN_META)
    if params:
        merged.update(params)
    body["params"] = merged
    return body


@pytest.fixture
def server() -> StdioMCPServer:
    return StdioMCPServer()


class TestProtocolFraming:
    """JSON-RPC envelope handling."""

    async def test_non_object_message_is_invalid_request(self, server: StdioMCPServer) -> None:
        response = await server.handle_message(["not", "an", "object"])
        assert response is not None
        assert response["error"]["code"] == ERROR_INVALID_REQUEST

    async def test_wrong_jsonrpc_version_rejected(self, server: StdioMCPServer) -> None:
        response = await server.handle_message({"jsonrpc": "1.0", "id": 1, "method": "ping"})
        assert response is not None
        assert response["error"]["code"] == ERROR_INVALID_REQUEST

    async def test_missing_method_rejected(self, server: StdioMCPServer) -> None:
        response = await server.handle_message({"jsonrpc": "2.0", "id": 1})
        assert response is not None
        assert response["error"]["code"] == ERROR_INVALID_REQUEST

    async def test_notification_receives_no_response(self, server: StdioMCPServer) -> None:
        # The specification forbids responding to a notification.
        response = await server.handle_message(
            {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}
        )
        assert response is None

    async def test_non_object_params_rejected(self, server: StdioMCPServer) -> None:
        response = await server.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": "nope"}
        )
        assert response is not None
        assert response["error"]["code"] == ERROR_INVALID_PARAMS

    async def test_unknown_method_is_method_not_found(self, server: StdioMCPServer) -> None:
        response = await server.handle_message(request("does/not/exist"))
        assert response is not None
        assert response["error"]["code"] == ERROR_METHOD_NOT_FOUND

    async def test_response_id_matches_request_id(self, server: StdioMCPServer) -> None:
        response = await server.handle_message(request("tools/list", id_="abc-123"))
        assert response is not None
        assert response["id"] == "abc-123"


class TestRequestMetadata:
    """The per-request metadata this revision requires."""

    async def test_missing_meta_rejected_with_invalid_params(self, server: StdioMCPServer) -> None:
        response = await server.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        )
        assert response is not None
        assert response["error"]["code"] == ERROR_INVALID_PARAMS
        # The message should tell the client how to proceed, not just refuse.
        assert "initialize" in response["error"]["message"]

    async def test_meta_without_protocol_version_rejected(self, server: StdioMCPServer) -> None:
        response = await server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/list",
                "params": {"_meta": {"io.modelcontextprotocol/clientInfo": {}}},
            }
        )
        assert response is not None
        assert response["error"]["code"] == ERROR_INVALID_PARAMS

    async def test_ping_does_not_require_meta(self, server: StdioMCPServer) -> None:
        # A liveness check should not depend on protocol negotiation.
        response = await server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "ping"})
        assert response is not None
        assert "result" in response

    async def test_discover_does_not_require_meta(self, server: StdioMCPServer) -> None:
        # server/discover is the era probe, so gating it behind _meta would make it
        # useless for its stated purpose.
        response = await server.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "server/discover", "params": {}}
        )
        assert response is not None
        assert "result" in response


class TestResultEnvelope:
    """Fields every result must carry in this revision."""

    async def test_result_declares_result_type(self, server: StdioMCPServer) -> None:
        response = await server.handle_message(request("tools/list"))
        assert response is not None
        assert response["result"]["resultType"] == "complete"

    async def test_result_reports_server_info(self, server: StdioMCPServer) -> None:
        response = await server.handle_message(request("tools/list"))
        assert response is not None
        info = response["result"]["_meta"]["io.modelcontextprotocol/serverInfo"]
        assert info["name"] == "qmesha"
        assert info["version"]


class TestDiscover:
    """server/discover, which servers MUST implement."""

    async def test_advertises_modern_protocol_version(self, server: StdioMCPServer) -> None:
        response = await server.handle_message(request("server/discover"))
        assert response is not None
        assert PROTOCOL_VERSION in response["result"]["supportedVersions"]

    async def test_advertises_legacy_versions_it_accepts(self, server: StdioMCPServer) -> None:
        # The legacy handshake is answered, so those versions must be advertised.
        response = await server.handle_message(request("server/discover"))
        assert response is not None
        assert "2025-11-25" in response["result"]["supportedVersions"]

    async def test_declares_tools_capability(self, server: StdioMCPServer) -> None:
        response = await server.handle_message(request("server/discover"))
        assert response is not None
        assert "tools" in response["result"]["capabilities"]

    async def test_instructions_warn_about_modelled_tools(self, server: StdioMCPServer) -> None:
        # The guidance is fed to an LLM, so it must not imply the modelled tools
        # are connected to anything.
        response = await server.handle_message(request("server/discover"))
        assert response is not None
        assert "modelled" in response["result"]["instructions"]


class TestLegacyHandshake:
    """Backwards compatibility with the pre-2026 initialize flow."""

    async def test_initialize_returns_negotiated_version(self) -> None:
        server = StdioMCPServer()
        response = await server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {}},
            }
        )
        assert response is not None
        assert response["result"]["protocolVersion"] == "2025-11-25"
        assert response["result"]["serverInfo"]["name"] == "qmesha"

    async def test_unsupported_requested_version_falls_back(self) -> None:
        server = StdioMCPServer()
        response = await server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "1999-01-01", "capabilities": {}},
            }
        )
        assert response is not None
        assert response["result"]["protocolVersion"] == "2025-11-25"

    async def test_after_initialize_requests_need_no_meta(self) -> None:
        # A legacy client established context via the handshake and will not send
        # per-request metadata, so requiring it would break the connection.
        server = StdioMCPServer()
        await server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {}},
            }
        )
        response = await server.handle_message(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
        )
        assert response is not None
        assert "result" in response, "legacy client should not be rejected for missing _meta"


class TestToolsList:
    async def test_lists_every_registered_tool(self, server: StdioMCPServer) -> None:
        response = await server.handle_message(request("tools/list"))
        assert response is not None
        assert len(response["result"]["tools"]) == len(server.tools)

    async def test_order_is_deterministic(self, server: StdioMCPServer) -> None:
        # Required so clients can cache the list and prompt caches stay warm.
        first = await server.handle_message(request("tools/list"))
        second = await server.handle_message(request("tools/list"))
        assert first is not None
        assert second is not None
        assert [t["name"] for t in first["result"]["tools"]] == [
            t["name"] for t in second["result"]["tools"]
        ]

    async def test_exposes_input_schema_not_parameters(self, server: StdioMCPServer) -> None:
        response = await server.handle_message(request("tools/list"))
        assert response is not None
        for tool in response["result"]["tools"]:
            assert "inputSchema" in tool, "MCP calls this inputSchema, not parameters"
            assert isinstance(tool["inputSchema"], dict), "inputSchema must never be null"

    async def test_annotates_implementation_status(self, server: StdioMCPServer) -> None:
        response = await server.handle_message(request("tools/list"))
        assert response is not None
        statuses = {
            tool["annotations"]["io.qmesha/implementation"] for tool in response["result"]["tools"]
        }
        assert statuses <= {"live", "modelled"}
        assert "modelled" in statuses, "the modelled tools must be discoverable as such"

    async def test_pagination_walks_the_whole_registry(self) -> None:
        tools = [
            {
                "name": f"tool_{i}",
                "description": f"Tool number {i}",
                "parameters": {"type": "object"},
                "category": "test",
            }
            for i in range(120)
        ]
        server = StdioMCPServer(tools=tools)
        seen: list[str] = []
        cursor: str | None = None
        while True:
            params = {"cursor": cursor} if cursor else {}
            response = await server.handle_message(request("tools/list", params))
            assert response is not None
            seen.extend(t["name"] for t in response["result"]["tools"])
            cursor = response["result"].get("nextCursor")
            if not cursor:
                break
        assert len(seen) == 120
        assert len(set(seen)) == 120, "pagination must not repeat or drop entries"

    async def test_malformed_cursor_rejected(self, server: StdioMCPServer) -> None:
        response = await server.handle_message(request("tools/list", {"cursor": "abc"}))
        assert response is not None
        assert response["error"]["code"] == ERROR_INVALID_PARAMS


class TestToolsCall:
    async def test_unknown_tool_is_a_protocol_error(self, server: StdioMCPServer) -> None:
        # Adjusting arguments cannot fix an unknown tool, so it is a protocol error.
        response = await server.handle_message(
            request("tools/call", {"name": "no_such_tool", "arguments": {}})
        )
        assert response is not None
        assert response["error"]["code"] == ERROR_METHOD_NOT_FOUND

    async def test_missing_tool_name_rejected(self, server: StdioMCPServer) -> None:
        response = await server.handle_message(request("tools/call", {"arguments": {}}))
        assert response is not None
        assert response["error"]["code"] == ERROR_INVALID_PARAMS

    async def test_non_object_arguments_rejected(self, server: StdioMCPServer) -> None:
        response = await server.handle_message(
            request("tools/call", {"name": "create_wiki_page", "arguments": "nope"})
        )
        assert response is not None
        assert response["error"]["code"] == ERROR_INVALID_PARAMS

    async def test_validation_failure_is_a_tool_error_not_protocol_error(
        self, server: StdioMCPServer
    ) -> None:
        # A model can correct a bad argument and retry, so the spec wants this
        # surfaced as a tool execution error.
        response = await server.handle_message(
            request("tools/call", {"name": "create_wiki_page", "arguments": {}})
        )
        assert response is not None
        assert "error" not in response
        assert response["result"]["isError"] is True
        assert "title" in response["result"]["content"][0]["text"]

    async def test_wrong_argument_type_is_a_tool_error(self, server: StdioMCPServer) -> None:
        response = await server.handle_message(
            request(
                "tools/call",
                {"name": "query_wiki_graph", "arguments": {"query": "x", "max_results": "ten"}},
            )
        )
        assert response is not None
        assert response["result"]["isError"] is True

    async def test_live_tool_executes(self, server: StdioMCPServer) -> None:
        response = await server.handle_message(
            request(
                "tools/call",
                {
                    "name": "create_wiki_page",
                    "arguments": {"title": "Stdio Test", "content": "body"},
                },
            )
        )
        assert response is not None
        assert response["result"]["isError"] is False
        assert response["result"]["structuredContent"]["status"] == "created"

    async def test_structured_content_is_also_serialized_as_text(
        self, server: StdioMCPServer
    ) -> None:
        # Recommended for clients that only read `content`.
        response = await server.handle_message(
            request(
                "tools/call",
                {
                    "name": "create_wiki_page",
                    "arguments": {"title": "Dual Encoding", "content": "body"},
                },
            )
        )
        assert response is not None
        result = response["result"]
        assert result["content"][0]["type"] == "text"
        assert json.loads(result["content"][0]["text"]) == result["structuredContent"]

    async def test_rate_limit_returns_tool_error(self) -> None:
        server = StdioMCPServer(rate_limiter=RateLimiter(max_calls=2, window_seconds=60.0))
        payload = {
            "name": "create_wiki_page",
            "arguments": {"title": "Rate", "content": "body"},
        }
        await server.handle_message(request("tools/call", payload))
        await server.handle_message(request("tools/call", payload))
        third = await server.handle_message(request("tools/call", payload))
        assert third is not None
        assert third["result"]["isError"] is True
        assert "rate limit" in third["result"]["content"][0]["text"].lower()


class TestRateLimiter:
    def test_allows_calls_within_limit(self) -> None:
        limiter = RateLimiter(max_calls=3, window_seconds=10.0)
        assert all(limiter.check("t", now=0.0 + i) for i in range(3))

    def test_blocks_beyond_limit(self) -> None:
        limiter = RateLimiter(max_calls=2, window_seconds=10.0)
        limiter.check("t", now=1.0)
        limiter.check("t", now=2.0)
        assert limiter.check("t", now=3.0) is False

    def test_window_slides(self) -> None:
        limiter = RateLimiter(max_calls=2, window_seconds=10.0)
        limiter.check("t", now=1.0)
        limiter.check("t", now=2.0)
        # Once the earlier calls age out, capacity returns.
        assert limiter.check("t", now=15.0) is True

    def test_limits_are_per_tool(self) -> None:
        limiter = RateLimiter(max_calls=1, window_seconds=10.0)
        assert limiter.check("a", now=1.0) is True
        assert limiter.check("b", now=1.0) is True, "one tool must not exhaust another's budget"


class TestSchemaValidation:
    def test_accepts_valid_arguments(self) -> None:
        schema = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}
        assert _validate_against_schema(schema, {"n": 5}) is None

    def test_reports_missing_required_property(self) -> None:
        schema = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}
        assert "missing required" in str(_validate_against_schema(schema, {}))

    def test_rejects_bool_for_integer(self) -> None:
        # bool subclasses int in Python, so this needs an explicit guard.
        schema = {"type": "object", "properties": {"n": {"type": "integer"}}}
        assert "boolean" in str(_validate_against_schema(schema, {"n": True}))

    def test_accepts_int_for_number(self) -> None:
        schema = {"type": "object", "properties": {"x": {"type": "number"}}}
        assert _validate_against_schema(schema, {"x": 3}) is None

    def test_enforces_enum(self) -> None:
        schema = {"type": "object", "properties": {"m": {"type": "string", "enum": ["a", "b"]}}}
        assert "must be one of" in str(_validate_against_schema(schema, {"m": "c"}))

    def test_ignores_undeclared_properties(self) -> None:
        schema = {"type": "object", "properties": {"n": {"type": "integer"}}}
        assert _validate_against_schema(schema, {"extra": "whatever"}) is None


class TestResultRendering:
    def test_string_return_becomes_text_content(self) -> None:
        assert _tool_result("hello")["content"][0]["text"] == "hello"

    def test_denied_status_is_flagged_as_error(self) -> None:
        # A governance refusal must not read as success, or the model will believe
        # the action happened.
        assert _tool_result({"status": "denied", "reason": "over limit"})["isError"] is True

    def test_pending_approval_is_flagged_as_error(self) -> None:
        assert _tool_result({"status": "pending_approval"})["isError"] is True

    def test_ordinary_payload_is_not_an_error(self) -> None:
        assert _tool_result({"status": "created"})["isError"] is False

    def test_tool_definition_maps_parameters_to_input_schema(self) -> None:
        rendered = _tool_to_mcp(
            {
                "name": "x",
                "description": "d",
                "parameters": {"type": "object"},
                "category": "c",
                "implementation": "live",
                "price_per_call_usd": 0.5,
            }
        )
        assert rendered["inputSchema"] == {"type": "object"}
        assert rendered["annotations"]["io.qmesha/pricePerCallUsd"] == 0.5

    def test_missing_schema_defaults_to_empty_object_schema(self) -> None:
        rendered = _tool_to_mcp({"name": "x", "description": "d"})
        assert rendered["inputSchema"]["type"] == "object"


class TestTransportLoop:
    """The newline-delimited framing over the actual streams."""

    async def test_invalid_json_yields_parse_error(self) -> None:
        server = StdioMCPServer()
        reader = asyncio.StreamReader()
        reader.feed_data(b"{not json}\n")
        reader.feed_eof()

        class Sink:
            def __init__(self) -> None:
                self.lines: list[str] = []

            def write(self, text: str) -> None:
                self.lines.append(text)

            def flush(self) -> None:
                return None

        sink = Sink()
        await server.serve(reader=reader, writer=sink)
        assert json.loads(sink.lines[0])["error"]["code"] == ERROR_PARSE

    async def test_blank_lines_are_skipped(self) -> None:
        server = StdioMCPServer()
        reader = asyncio.StreamReader()
        reader.feed_data(b"\n\n" + json.dumps(request("ping")).encode() + b"\n")
        reader.feed_eof()

        class Sink:
            def __init__(self) -> None:
                self.lines: list[str] = []

            def write(self, text: str) -> None:
                self.lines.append(text)

            def flush(self) -> None:
                return None

        sink = Sink()
        await server.serve(reader=reader, writer=sink)
        assert len(sink.lines) == 1, "blank lines must not produce responses"


class TestClientServerInterop:
    """
    Drive the server as a real subprocess using QMesha's own MCP client.

    This is the test that matters: it exercises process spawning, pipe framing,
    era negotiation, and both error mechanisms across a genuine process boundary,
    rather than asserting the server agrees with itself.
    """

    @pytest.fixture
    async def client(self, tmp_path: Any) -> Any:
        import os

        from qmesha.mcp_client import MCPClient, StdioTransport

        env = dict(os.environ)
        env["QMESHA_OBSIDIAN_VAULT_PATH"] = str(tmp_path / "vault")
        env["QMESHA_MCP_ALLOW_UNAUTHENTICATED"] = "true"
        connection = MCPClient(
            server_id="qmesha-under-test",
            transport=StdioTransport(
                command=[sys.executable, "-m", "qmesha.mcp_servers.stdio_server"],
                env=env,
            ),
        )
        try:
            yield connection
        finally:
            await connection.close()

    async def test_client_discovers_tools(self, client: Any) -> None:
        tools = await client.list_tools()
        assert len(tools) == 10
        assert any(t.name == "create_wiki_page" for t in tools)

    async def test_client_detects_modern_era(self, client: Any) -> None:
        await client.list_tools()
        # False means modern; the probe should have succeeded via server/discover.
        assert client.transport._legacy_negotiated is False

    async def test_client_invokes_a_live_tool(self, client: Any) -> None:
        result = await client.call_tool(
            "create_wiki_page", {"title": "Interop", "content": "written over stdio"}
        )
        assert result.is_error is False
        assert result.structured_content["status"] == "created"

    async def test_round_trip_write_then_read(self, client: Any) -> None:
        await client.call_tool("create_wiki_page", {"title": "Findable Page", "content": "needle"})
        found = await client.call_tool("query_wiki_graph", {"query": "Findable"})
        assert found.is_error is False
        assert "Findable" in found.text

    async def test_unknown_tool_raises_protocol_error(self, client: Any) -> None:
        from qmesha.mcp_client import MCPProtocolError

        with pytest.raises(MCPProtocolError):
            await client.call_tool("not_a_real_tool", {})

    async def test_validation_error_surfaces_as_tool_error(self, client: Any) -> None:
        result = await client.call_tool("create_wiki_page", {})
        assert result.is_error is True
        assert "title" in result.text
