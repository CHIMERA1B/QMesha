"""
Tests for the Model Context Protocol client.

Interoperability is the whole point of a protocol client, so these tests check
conformance rather than convenience: that required headers are present and
mirror the body, that both permitted response shapes are handled, that
pagination is followed, that protocol errors and tool execution errors stay
distinguishable, and that malformed tool definitions are rejected individually
rather than poisoning the whole listing.

The stdio transport is exercised against a real subprocess, since the framing
and process lifecycle are much of what could break.
"""

from __future__ import annotations

import json
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

from qmesha.mcp_client import (
    CLIENT_INFO,
    PROTOCOL_VERSION,
    MCPClient,
    MCPProtocolError,
    MCPTool,
    MCPToolExecutionError,
    MCPToolResult,
    MCPTransportError,
    StdioTransport,
    StreamableHTTPTransport,
    _encode_header_value,
    _validate_header_annotations,
    build_transport,
    discover_tools,
)

# ═══════════════════════════════════════════════════════════════
# Reference stdio server
# ═══════════════════════════════════════════════════════════════

SERVER_SOURCE = textwrap.dedent(
    """
    import json, sys

    TOOLS_PAGE_1 = [
        {
            "name": "add",
            "description": "Add two integers.",
            "inputSchema": {
                "type": "object",
                "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}},
                "required": ["a", "b"],
            },
            "outputSchema": {"type": "object", "properties": {"sum": {"type": "integer"}}},
        },
        {
            "name": "fail_tool",
            "description": "Always reports an execution error.",
            "inputSchema": {"type": "object"},
        },
    ]
    TOOLS_PAGE_2 = [
        {
            "name": "bad_header",
            "description": "Invalid x-mcp-header annotation.",
            "inputSchema": {
                "type": "object",
                "properties": {"amount": {"type": "number", "x-mcp-header": "Amount"}},
            },
        },
    ]

    def handle(msg):
        mid = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") or {}
        if method == "tools/list":
            if not params.get("cursor"):
                return {"jsonrpc": "2.0", "id": mid,
                        "result": {"tools": TOOLS_PAGE_1, "nextCursor": "page2"}}
            return {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS_PAGE_2}}
        if method == "tools/call":
            name = params.get("name")
            args = params.get("arguments") or {}
            if name == "add":
                total = args.get("a", 0) + args.get("b", 0)
                return {"jsonrpc": "2.0", "id": mid, "result": {
                    "content": [{"type": "text", "text": str(total)}],
                    "structuredContent": {"sum": total}}}
            if name == "fail_tool":
                return {"jsonrpc": "2.0", "id": mid, "result": {
                    "content": [{"type": "text", "text": "upstream API rejected the request"}],
                    "isError": True}}
            return {"jsonrpc": "2.0", "id": mid,
                    "error": {"code": -32602, "message": "Unknown tool: %s" % name}}
        return {"jsonrpc": "2.0", "id": mid,
                "error": {"code": -32601, "message": "Method not found"}}

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        # Emit a stray diagnostic to prove the client tolerates non-JSON noise.
        sys.stdout.write("starting up\\n")
        sys.stdout.flush()
        sys.stdout.write(json.dumps(handle(json.loads(line))) + "\\n")
        sys.stdout.flush()
    """
)


@pytest.fixture
def stdio_server(tmp_path: Path) -> list[str]:
    script = tmp_path / "reference_mcp_server.py"
    script.write_text(SERVER_SOURCE)
    return [sys.executable, str(script)]


# ═══════════════════════════════════════════════════════════════
# Header encoding and validation
# ═══════════════════════════════════════════════════════════════


class TestHeaderValueEncoding:
    def test_plain_ascii_passes_through(self):
        assert _encode_header_value("getUser") == "getUser"

    def test_non_ascii_is_base64_sentinel_encoded(self):
        encoded = _encode_header_value("café")
        assert encoded.startswith("=?base64?")
        assert encoded.endswith("?=")

    def test_value_matching_the_sentinel_is_itself_encoded(self):
        """
        Otherwise a literal value could be mistaken for encoded content.
        """
        encoded = _encode_header_value("=?base64?abc?=")
        assert encoded != "=?base64?abc?="
        assert encoded.startswith("=?base64?")

    def test_surrounding_whitespace_forces_encoding(self):
        assert _encode_header_value("  padded  ").startswith("=?base64?")


class TestToolDefinitionValidation:
    def test_valid_annotation_accepted(self):
        tool = MCPTool(
            name="query",
            input_schema={
                "type": "object",
                "properties": {"region": {"type": "string", "x-mcp-header": "Region"}},
            },
        )
        assert _validate_header_annotations(tool) is None
        assert tool.header_params() == {"region": "Region"}

    def test_number_type_is_rejected(self):
        """Floats are excluded because their text form is not round-trip safe."""
        tool = MCPTool(
            name="pay",
            input_schema={
                "type": "object",
                "properties": {"amount": {"type": "number", "x-mcp-header": "Amount"}},
            },
        )
        assert "only string, integer, and boolean" in _validate_header_annotations(tool)

    def test_duplicate_header_names_rejected(self):
        tool = MCPTool(
            name="dup",
            input_schema={
                "type": "object",
                "properties": {
                    "a": {"type": "string", "x-mcp-header": "Same"},
                    "b": {"type": "string", "x-mcp-header": "same"},
                },
            },
        )
        assert "duplicate" in _validate_header_annotations(tool)

    def test_empty_header_name_rejected(self):
        tool = MCPTool(
            name="empty",
            input_schema={
                "type": "object",
                "properties": {"a": {"type": "string", "x-mcp-header": ""}},
            },
        )
        assert "empty" in _validate_header_annotations(tool)

    def test_qualified_name_disambiguates_by_server(self):
        """
        Tool names are unique only within a server.
        """
        assert MCPTool(name="search", server_id="docs").qualified_name == "docs.search"
        assert MCPTool(name="search").qualified_name == "search"


class TestToolResult:
    def test_text_joins_only_text_blocks(self):
        result = MCPToolResult(
            content=[
                {"type": "text", "text": "line one"},
                {"type": "image", "data": "base64..."},
                {"type": "text", "text": "line two"},
            ]
        )
        assert result.text == "line one\nline two"


# ═══════════════════════════════════════════════════════════════
# stdio transport
# ═══════════════════════════════════════════════════════════════


class TestStdioTransport:
    @pytest.mark.asyncio
    async def test_lists_tools_across_pages_and_rejects_invalid(self, stdio_server):
        """
        Pagination must be followed, and one bad definition must not hide the rest.
        """
        async with MCPClient("ref", StdioTransport(stdio_server)) as client:
            tools = await client.list_tools()

        names = [t.name for t in tools]
        assert names == ["add", "fail_tool"]  # bad_header excluded
        assert tools[0].output_schema is not None

    @pytest.mark.asyncio
    async def test_invokes_a_tool_and_returns_structured_content(self, stdio_server):
        async with MCPClient("ref", StdioTransport(stdio_server)) as client:
            result = await client.call_tool("add", {"a": 17, "b": 25})

        assert result.text == "42"
        assert result.structured_content == {"sum": 42}
        assert result.is_error is False

    @pytest.mark.asyncio
    async def test_execution_error_is_returned_not_raised_by_default(self, stdio_server):
        """
        Tool execution errors carry feedback a model can act on, so the default
        surfaces them rather than aborting the agent's turn.
        """
        async with MCPClient("ref", StdioTransport(stdio_server)) as client:
            result = await client.call_tool("fail_tool", {})

        assert result.is_error is True
        assert "upstream API rejected" in result.text

    @pytest.mark.asyncio
    async def test_execution_error_raises_when_requested(self, stdio_server):
        async with MCPClient("ref", StdioTransport(stdio_server)) as client:
            with pytest.raises(MCPToolExecutionError, match="upstream API"):
                await client.call_tool("fail_tool", {}, raise_on_tool_error=True)

    @pytest.mark.asyncio
    async def test_protocol_error_raises_with_code(self, stdio_server):
        async with MCPClient("ref", StdioTransport(stdio_server)) as client:
            with pytest.raises(MCPProtocolError) as excinfo:
                await client.call_tool("nonexistent", {})
        assert excinfo.value.code == -32602

    @pytest.mark.asyncio
    async def test_tool_cache_avoids_a_second_listing(self, stdio_server):
        async with MCPClient("ref", StdioTransport(stdio_server)) as client:
            first = await client.list_tools()
            second = await client.list_tools()
            assert first is second
            client.invalidate_tool_cache()
            assert await client.list_tools() is not first

    @pytest.mark.asyncio
    async def test_missing_executable_raises_transport_error(self):
        transport = StdioTransport(["/nonexistent/mcp-server-binary"])
        client = MCPClient("dead", transport)
        with pytest.raises(MCPTransportError, match="Could not start"):
            await client.list_tools()
        await client.close()

    @pytest.mark.asyncio
    async def test_timeout_is_enforced(self, tmp_path):
        """A server that never answers must not hang the caller forever."""
        script = tmp_path / "silent.py"
        script.write_text("import sys\nfor line in sys.stdin:\n    pass\n")
        transport = StdioTransport([sys.executable, str(script)])
        client = MCPClient("silent", transport, default_timeout=0.5)
        with pytest.raises(MCPTransportError, match="timed out"):
            await client.list_tools()
        await client.close()

    @pytest.mark.asyncio
    async def test_empty_command_rejected(self):
        with pytest.raises(ValueError, match="non-empty command"):
            StdioTransport([])


# ═══════════════════════════════════════════════════════════════
# Streamable HTTP transport
# ═══════════════════════════════════════════════════════════════


class FakeHTTPResponse:
    def __init__(
        self,
        payload: Any = None,
        status_code: int = 200,
        content_type: str = "application/json",
        sse_lines: list[str] | None = None,
    ) -> None:
        self._payload = payload
        self.status_code = status_code
        self.headers = {"content-type": content_type}
        self._sse_lines = sse_lines or []
        self.text = json.dumps(payload) if payload is not None else ""

    def json(self) -> Any:
        if self._payload is None:
            raise json.JSONDecodeError("no payload", "", 0)
        return self._payload

    async def aiter_lines(self):
        for line in self._sse_lines:
            yield line


class RecordingHTTPClient:
    """Captures requests so header and body conformance can be asserted."""

    def __init__(self, responses: list[FakeHTTPResponse]) -> None:
        self._responses = responses
        self.requests: list[dict[str, Any]] = []

    async def post(self, url: str, json: Any = None, headers: Any = None, timeout: Any = None):
        self.requests.append({"url": url, "body": json, "headers": headers or {}})
        return self._responses[min(len(self.requests) - 1, len(self._responses) - 1)]

    async def aclose(self) -> None:  # pragma: no cover - interface completeness
        pass


def _http_client(responses: list[FakeHTTPResponse]) -> tuple[MCPClient, RecordingHTTPClient]:
    http = RecordingHTTPClient(responses)
    transport = StreamableHTTPTransport("https://example.com/mcp", client=http)
    return MCPClient("remote", transport), http


class TestStreamableHTTPConformance:
    @pytest.mark.asyncio
    async def test_required_headers_are_sent_and_mirror_the_body(self):
        """
        Servers reject requests whose headers disagree with the body, so the
        mirrored values must be derived from the same source.
        """
        response = FakeHTTPResponse(
            {"jsonrpc": "2.0", "id": "x", "result": {"content": [{"type": "text", "text": "ok"}]}}
        )
        client, http = _http_client([response])
        await client.call_tool("echo", {"text": "hi"})

        request = http.requests[0]
        headers, body = request["headers"], request["body"]

        assert headers["MCP-Protocol-Version"] == PROTOCOL_VERSION
        assert headers["Mcp-Method"] == "tools/call"
        assert headers["Mcp-Name"] == "echo" == body["params"]["name"]
        # `_meta` belongs inside `params`: the schema declares it a required member
        # of RequestParams, not of the JSON-RPC envelope.
        assert (
            headers["MCP-Protocol-Version"]
            == (body["params"]["_meta"]["io.modelcontextprotocol/protocolVersion"])
        )
        # Both response shapes are legal, so both must be advertised.
        assert "application/json" in headers["Accept"]
        assert "text/event-stream" in headers["Accept"]

    @pytest.mark.asyncio
    async def test_request_metadata_is_present_in_the_body(self):
        """
        The modern revision replaced the initialize handshake with per-request
        metadata, so every request must carry it.
        """
        response = FakeHTTPResponse({"jsonrpc": "2.0", "id": "x", "result": {"tools": []}})
        client, http = _http_client([response])
        await client.list_tools()

        body = http.requests[0]["body"]
        assert "_meta" not in body, "_meta belongs in params, not the envelope"
        meta = body["params"]["_meta"]
        assert meta["io.modelcontextprotocol/protocolVersion"] == PROTOCOL_VERSION
        assert meta["io.modelcontextprotocol/clientInfo"] == CLIENT_INFO
        assert "io.modelcontextprotocol/clientCapabilities" in meta

    @pytest.mark.asyncio
    async def test_sse_response_is_parsed_and_notifications_skipped(self):
        """
        A stream may carry keep-alive comments and progress notifications before
        the response; only the correlated response should be returned.
        """
        sse = FakeHTTPResponse(
            content_type="text/event-stream",
            sse_lines=[
                ":keep-alive",
                "",
                "data: "
                + json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "method": "notifications/progress",
                        "params": {"progress": 50},
                    }
                ),
                "",
                "data: "
                + json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": "ignored-other-request",
                        "method": "notifications/message",
                    }
                ),
                "",
                "data: "
                + json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "result": {"content": [{"type": "text", "text": "streamed answer"}]},
                    }
                ),
                "",
            ],
        )
        client, http = _http_client([sse])
        # The client generates its own id, so align the reference server's reply.
        transport = client.transport
        original = transport._build_body  # noqa: SLF001

        def build(method, params):
            body = original(method, params)
            sse._sse_lines[-2] = "data: " + json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {"content": [{"type": "text", "text": "streamed answer"}]},
                }
            )
            return body

        transport._build_body = build  # noqa: SLF001
        result = await client.call_tool("slow", {})
        assert result.text == "streamed answer"

    @pytest.mark.asyncio
    async def test_multiline_sse_data_is_reassembled(self):
        """SSE permits a payload split across several data: lines."""
        client, http = _http_client([FakeHTTPResponse({"jsonrpc": "2.0", "result": {}})])
        transport = client.transport
        parsed = transport._parse_sse_event(['{"jsonrpc": "2.0",', '"id": "a", "result": {}}'])  # noqa: SLF001
        assert parsed == {"jsonrpc": "2.0", "id": "a", "result": {}}

    @pytest.mark.asyncio
    async def test_stream_closing_without_a_response_raises(self):
        empty = FakeHTTPResponse(content_type="text/event-stream", sse_lines=[":ping", ""])
        client, _ = _http_client([empty])
        with pytest.raises(MCPProtocolError, match="closed before returning"):
            await client.list_tools()

    @pytest.mark.asyncio
    async def test_json_rpc_error_body_on_http_error_is_surfaced(self):
        error = FakeHTTPResponse(
            {"jsonrpc": "2.0", "error": {"code": -32020, "message": "HeaderMismatch"}},
            status_code=400,
        )
        client, _ = _http_client([error])
        with pytest.raises(MCPProtocolError, match="HeaderMismatch"):
            await client.list_tools()

    @pytest.mark.asyncio
    async def test_method_not_found_is_reported_distinctly(self):
        error = FakeHTTPResponse(
            {"jsonrpc": "2.0", "error": {"code": -32601, "message": "Method not found"}},
            status_code=404,
        )
        client, _ = _http_client([error])
        with pytest.raises(MCPProtocolError, match="does not implement"):
            await client.list_tools()

    @pytest.mark.asyncio
    async def test_pagination_is_followed_over_http(self):
        page1 = FakeHTTPResponse(
            {
                "jsonrpc": "2.0",
                "id": "1",
                "result": {"tools": [{"name": "one", "inputSchema": {}}], "nextCursor": "c2"},
            }
        )
        page2 = FakeHTTPResponse(
            {"jsonrpc": "2.0", "id": "2", "result": {"tools": [{"name": "two", "inputSchema": {}}]}}
        )
        client, http = _http_client([page1, page2])
        tools = await client.list_tools()

        assert [t.name for t in tools] == ["one", "two"]
        assert http.requests[1]["body"]["params"]["cursor"] == "c2"


# ═══════════════════════════════════════════════════════════════
# Transport construction and multi-server discovery
# ═══════════════════════════════════════════════════════════════


class TestTransportConstruction:
    def test_url_config_builds_http_transport(self):
        assert isinstance(
            build_transport({"url": "https://example.com/mcp"}), StreamableHTTPTransport
        )

    def test_command_list_builds_stdio_transport(self):
        assert isinstance(build_transport({"command": ["uvx", "server"]}), StdioTransport)

    def test_string_command_is_combined_with_args(self):
        transport = build_transport({"command": "uvx", "args": ["mcp-server-time"]})
        assert isinstance(transport, StdioTransport)
        assert transport.command == ["uvx", "mcp-server-time"]

    def test_config_without_url_or_command_rejected(self):
        with pytest.raises(ValueError, match="either 'url' or 'command'"):
            build_transport({"description": "not enough information"})


class TestDiscovery:
    @pytest.mark.asyncio
    async def test_unreachable_server_does_not_prevent_discovery(self, stdio_server):
        """
        An agent should still be able to use the tools it can reach.
        """
        tools = await discover_tools(
            {
                "good": {"command": stdio_server},
                "broken": {"command": ["/nonexistent/binary"]},
            }
        )
        assert [t.qualified_name for t in tools] == ["good.add", "good.fail_tool"]

    @pytest.mark.asyncio
    async def test_no_servers_yields_no_tools(self):
        assert await discover_tools({}) == []
