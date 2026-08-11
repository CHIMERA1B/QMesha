#!/usr/bin/env python3
"""
MCP tool discovery and invocation.

Starts a small MCP server as a subprocess, discovers the tools it advertises, and calls one
over the protocol. No credentials, no external services, and no network beyond a pipe to a
child process.

The server used here is written inline so the example is self-contained and so the protocol
traffic is visible rather than hidden behind a vendor SDK. QMesha's client implements MCP
revision 2026-07-28, which removed the `initialize` handshake and protocol sessions, with
negotiation fallback for the 2025 revisions.

Usage:
    python examples/03_mcp_tool_discovery.py
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path

from qmesha.mcp_client import MCPClient, StdioTransport

# A minimal spec-compliant server: JSON-RPC over stdio, `tools/list` and `tools/call`.
SERVER_SOURCE = """
import json
import sys


TOOLS = [
    {
        "name": "add",
        "description": "Add two integers.",
        "inputSchema": {
            "type": "object",
            "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}},
            "required": ["a", "b"],
        },
    },
    {
        "name": "reverse",
        "description": "Reverse a string.",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    },
]


def handle(request):
    method = request.get("method")
    request_id = request.get("id")

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": TOOLS}}

    if method == "tools/call":
        params = request.get("params", {})
        name = params.get("name")
        args = params.get("arguments", {})

        if name == "add":
            total = args["a"] + args["b"]
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"content": [{"type": "text", "text": str(total)}]},
            }

        if name == "reverse":
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"content": [{"type": "text", "text": args["text"][::-1]}]},
            }

        # A tool that exists but fails is reported through `isError`, which is
        # distinct from a protocol-level error.
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "content": [{"type": "text", "text": f"no such tool: {name}"}],
                "isError": True,
            },
        }

    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": -32601, "message": f"method not found: {method}"},
    }


for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    sys.stdout.write(json.dumps(handle(json.loads(line))) + "\\n")
    sys.stdout.flush()
"""


async def main() -> None:
    print("QMesha — MCP tool discovery\n")

    with tempfile.TemporaryDirectory() as tmp:
        server_path = Path(tmp) / "reference_server.py"
        server_path.write_text(SERVER_SOURCE)

        transport = StdioTransport(command=[sys.executable, str(server_path)])
        client = MCPClient(server_id="reference", transport=transport)

        async with client:
            tools = await client.list_tools()
            print(f"Discovered {len(tools)} tools:")
            for tool in tools:
                print(f"  {tool.name:<10} {tool.description}")

            print()

            result = await client.call_tool("add", {"a": 17, "b": 25})
            print(f"  add(17, 25)          -> {result.text}")

            result = await client.call_tool("reverse", {"text": "governance"})
            print(f"  reverse('governance')-> {result.text}")

            # A tool-level failure surfaces as `is_error` rather than raising, so
            # a caller can distinguish "the tool ran and failed" from "the call
            # never happened".
            result = await client.call_tool("nonexistent", {})
            print(f"  nonexistent()        -> is_error={result.is_error}: {result.text}")

    print(
        "\nDiscovery and invocation both went over the wire. Register servers for "
        "ordinary use with QMESHA_MCP_SERVERS."
    )


if __name__ == "__main__":
    asyncio.run(main())
