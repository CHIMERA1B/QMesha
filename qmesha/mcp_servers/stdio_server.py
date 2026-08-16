"""
QMesha stdio MCP server — exposes QMesha's tools over the Model Context Protocol.

This is a genuine MCP server: newline-delimited JSON-RPC 2.0 over stdin/stdout, so
any MCP client (Claude Desktop, Cursor, or QMesha's own client) can connect to it.
It is deliberately separate from ``qmesha_platform_server``, which serves a
REST-shaped HTTP API for callers that are not MCP clients.

Targets protocol revision ``2026-07-28``, in which:

* There is no ``initialize`` handshake and no protocol-level session. Each request
  carries its own context in ``_meta``, and a stdio process is explicitly not a
  session — clients may interleave unrelated requests on one connection.
* Every result carries a ``resultType``.
* Error codes are constrained: ``-32020`` upwards is reserved for the
  specification, so this server emits only standard JSON-RPC codes.

Clients speaking revisions ``2025-03-26`` through ``2025-11-25`` are still common
(Claude Desktop and Cursor among them), so the legacy ``initialize`` handshake is
also answered.

The distinction between the two error mechanisms is load-bearing here. A policy
refusal is returned as a *tool execution error* (``isError: true``) rather than a
JSON-RPC error, because a refused spend is actionable information the model should
see and reason about, not a malformed request.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from collections import deque
from typing import Any

import structlog

from qmesha.config import settings
from qmesha.mcp_servers.qmesha_platform_server import (
    TOOL_DEFINITIONS,
    dispatch_tool_call,
)

logger = structlog.get_logger(__name__)

PROTOCOL_VERSION = "2026-07-28"
SUPPORTED_LEGACY_VERSIONS = (
    "2025-03-26",
    "2025-06-18",
    "2025-11-25",
)

SERVER_INFO: dict[str, Any] = {"name": "qmesha", "version": settings.version}

# Standard JSON-RPC 2.0 codes only. The -32000..-32019 range is legacy and
# -32020..-32099 is reserved for the specification, so a third-party server must
# not allocate in either.
ERROR_PARSE = -32700
ERROR_INVALID_REQUEST = -32600
ERROR_METHOD_NOT_FOUND = -32601
ERROR_INVALID_PARAMS = -32602
ERROR_INTERNAL = -32603

META_PROTOCOL_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CLIENT_INFO = "io.modelcontextprotocol/clientInfo"
META_CLIENT_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
META_SERVER_INFO = "io.modelcontextprotocol/serverInfo"

# The specification requires servers to rate limit tool invocations. The policy
# engine governs how much a caller may spend, which is a different question from
# how often it may call: an unpriced tool is free but not costless.
RATE_LIMIT_MAX_CALLS = 120
RATE_LIMIT_WINDOW_SECONDS = 60.0


class RateLimiter:
    """Sliding-window call limiter, applied per tool."""

    def __init__(self, max_calls: int, window_seconds: float) -> None:
        self.max_calls = max_calls
        self.window_seconds = window_seconds
        self._calls: dict[str, deque[float]] = {}

    def check(self, key: str, now: float | None = None) -> bool:
        """Record a call and report whether it is within the limit."""
        moment = time.monotonic() if now is None else now
        window = self._calls.setdefault(key, deque())
        cutoff = moment - self.window_seconds
        while window and window[0] < cutoff:
            window.popleft()
        if len(window) >= self.max_calls:
            return False
        window.append(moment)
        return True


def _tool_to_mcp(definition: dict[str, Any]) -> dict[str, Any]:
    """
    Render an internal tool definition as an MCP ``Tool``.

    The internal registry uses ``parameters``; MCP uses ``inputSchema``. The
    implementation status travels in ``annotations`` as well as the description,
    so a client can filter on it programmatically instead of parsing prose.
    """
    schema = definition.get("parameters") or {"type": "object", "additionalProperties": False}
    annotations: dict[str, Any] = {
        # Namespaced to avoid colliding with annotations the specification may
        # define later.
        "io.qmesha/implementation": definition.get("implementation", "live"),
        "io.qmesha/category": definition.get("category", "general"),
    }
    price = definition.get("price_per_call_usd", 0.0)
    if price:
        annotations["io.qmesha/pricePerCallUsd"] = price
    return {
        "name": definition["name"],
        "title": definition["name"].replace("_", " ").title(),
        "description": definition["description"],
        "inputSchema": schema,
        "annotations": annotations,
    }


class StdioMCPServer:
    """Serves QMesha's tool registry over newline-delimited JSON-RPC on stdio."""

    def __init__(
        self,
        tools: list[dict[str, Any]] | None = None,
        rate_limiter: RateLimiter | None = None,
    ) -> None:
        # Registry order is preserved: the specification asks for a deterministic
        # ordering so clients can cache the tool list.
        self.tools = list(tools if tools is not None else TOOL_DEFINITIONS)
        self.rate_limiter = rate_limiter or RateLimiter(
            RATE_LIMIT_MAX_CALLS, RATE_LIMIT_WINDOW_SECONDS
        )

    # ── Message handling ──────────────────────────────────────

    async def handle_message(self, message: Any) -> dict[str, Any] | None:
        """
        Process one decoded JSON-RPC message.

        Returns the response to send, or ``None`` for notifications, which the
        specification forbids answering.
        """
        if not isinstance(message, dict):
            return self._error(None, ERROR_INVALID_REQUEST, "Request must be a JSON object")

        if message.get("jsonrpc") != "2.0":
            return self._error(
                message.get("id"), ERROR_INVALID_REQUEST, "Only JSON-RPC 2.0 is supported"
            )

        method = message.get("method")
        if not isinstance(method, str):
            return self._error(message.get("id"), ERROR_INVALID_REQUEST, "Missing method")

        request_id = message.get("id")
        if request_id is None:
            # A notification. Nothing this server exposes requires acting on one,
            # but answering would violate the specification.
            logger.debug("mcp_stdio_notification", method=method)
            return None

        params = message.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return self._error(request_id, ERROR_INVALID_PARAMS, "params must be an object")

        try:
            return await self._dispatch(request_id, method, params)
        except Exception as exc:  # pragma: no cover - defensive
            logger.exception("mcp_stdio_unhandled", method=method)
            return self._error(request_id, ERROR_INTERNAL, f"Internal error: {exc}")

    async def _dispatch(
        self, request_id: Any, method: str, params: dict[str, Any]
    ) -> dict[str, Any]:
        # The legacy handshake is answered without requiring 2026-07-28 metadata,
        # since a client performing it is by definition on an earlier revision.
        if method == "initialize":
            return self._handle_legacy_initialize(request_id, params)

        if method == "ping":
            return self._result(request_id, {})

        # Servers MUST implement server/discover, and it is the documented probe a
        # modern client uses to determine the server's era. Gating it behind the
        # _meta check would defeat its purpose, so it is answered unconditionally.
        if method == "server/discover":
            return self._handle_discover(request_id)

        meta_error = self._validate_meta(request_id, params)
        if meta_error is not None:
            return meta_error

        if method == "tools/list":
            return self._handle_tools_list(request_id, params)

        if method == "tools/call":
            return await self._handle_tools_call(request_id, params)

        return self._error(request_id, ERROR_METHOD_NOT_FOUND, f"Unknown method: {method}")

    def _validate_meta(self, request_id: Any, params: dict[str, Any]) -> dict[str, Any] | None:
        """
        Enforce the per-request metadata this revision requires.

        A client that omits the protocol version is either on an older revision or
        malformed; either way the specification says to reject with -32602 rather
        than guess. Clients that performed the legacy handshake are exempt, which
        is handled by :meth:`_handle_legacy_initialize` recording the negotiation.
        """
        if self._legacy_negotiated:
            return None
        meta = params.get("_meta")
        if not isinstance(meta, dict) or META_PROTOCOL_VERSION not in meta:
            return self._error(
                request_id,
                ERROR_INVALID_PARAMS,
                (
                    f"Missing required _meta field {META_PROTOCOL_VERSION!r}. "
                    f"This server speaks {PROTOCOL_VERSION}; clients on "
                    "2025-11-25 or earlier should send an initialize request first."
                ),
            )
        return None

    _legacy_negotiated: bool = False

    def _handle_legacy_initialize(self, request_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        """
        Answer the pre-2026 ``initialize`` handshake.

        Deployed clients overwhelmingly still perform this, so refusing it would
        make the server unusable in practice for the sake of purity.
        """
        requested = params.get("protocolVersion")
        negotiated = (
            requested
            if isinstance(requested, str) and requested in SUPPORTED_LEGACY_VERSIONS
            else SUPPORTED_LEGACY_VERSIONS[-1]
        )
        self._legacy_negotiated = True
        logger.info("mcp_stdio_legacy_initialize", requested=requested, negotiated=negotiated)
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "protocolVersion": negotiated,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
                "instructions": (
                    "QMesha exposes MCP tool discovery and invocation, a local-first "
                    "Markdown knowledge vault, and multi-role deliberation. Priced "
                    "actions are checked against a policy engine before they run; a "
                    "refusal is returned as a tool error explaining which limit "
                    "applied. Tools annotated as 'modelled' return representative "
                    "data and are not connected to any external service."
                ),
            },
        }

    def _handle_discover(self, request_id: Any) -> dict[str, Any]:
        """
        Advertise supported protocol versions and capabilities.

        The legacy revisions are listed as supported because the legacy
        ``initialize`` handshake is answered too, so a client that prefers one of
        them can select it.
        """
        return self._result(
            request_id,
            {
                "supportedVersions": [PROTOCOL_VERSION, *SUPPORTED_LEGACY_VERSIONS],
                "capabilities": {"tools": {"listChanged": False}},
                "instructions": (
                    "QMesha exposes MCP tool discovery and invocation, a local-first "
                    "Markdown knowledge vault, and multi-role deliberation. Priced "
                    "actions are evaluated by a policy engine before they run: a call "
                    "that exceeds the per-action limit or the cumulative ceiling is "
                    "refused and returns a tool error naming the limit, and nothing is "
                    "charged for it. Tools whose 'io.qmesha/implementation' annotation "
                    "reads 'modelled' return representative data and are not connected "
                    "to any external service; prefer the 'live' tools."
                ),
            },
        )

    def _handle_tools_list(self, request_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        """
        List tools, with cursor pagination.

        The cursor is an opaque string as far as the client is concerned; here it
        encodes an offset into the deterministic registry order.
        """
        page_size = 50
        cursor = params.get("cursor")
        start = 0
        if cursor is not None:
            if not isinstance(cursor, str) or not cursor.isdigit():
                return self._error(request_id, ERROR_INVALID_PARAMS, "Invalid cursor")
            start = int(cursor)
            if start > len(self.tools):
                return self._error(request_id, ERROR_INVALID_PARAMS, "Cursor out of range")

        page = self.tools[start : start + page_size]
        result: dict[str, Any] = {"tools": [_tool_to_mcp(tool) for tool in page]}
        if start + page_size < len(self.tools):
            result["nextCursor"] = str(start + page_size)
        return self._result(request_id, result)

    async def _handle_tools_call(self, request_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        if not isinstance(name, str) or not name:
            return self._error(request_id, ERROR_INVALID_PARAMS, "Missing tool name")

        definition = next((tool for tool in self.tools if tool["name"] == name), None)
        if definition is None:
            # Unknown tool is a protocol error per the specification: adjusting
            # arguments cannot fix it.
            return self._error(request_id, ERROR_METHOD_NOT_FOUND, f"Unknown tool: {name}")

        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return self._error(request_id, ERROR_INVALID_PARAMS, "arguments must be an object")

        schema_error = _validate_against_schema(definition.get("parameters") or {}, arguments)
        if schema_error is not None:
            # Input validation failures are tool execution errors, not protocol
            # errors: the model can correct them and retry.
            return self._tool_error(request_id, f"Invalid arguments: {schema_error}")

        if not self.rate_limiter.check(name):
            return self._tool_error(
                request_id,
                (
                    f"Rate limit exceeded for {name}: more than "
                    f"{self.rate_limiter.max_calls} calls in "
                    f"{self.rate_limiter.window_seconds:.0f}s. Retry later."
                ),
            )

        try:
            outcome = await dispatch_tool_call(name, arguments)
        except TypeError as exc:
            # A signature mismatch is feedback the model can act on.
            return self._tool_error(request_id, f"Invalid arguments for {name}: {exc}")
        except ValueError as exc:
            return self._tool_error(request_id, str(exc))
        except Exception as exc:
            logger.exception("mcp_stdio_tool_failed", tool=name)
            return self._tool_error(request_id, f"{type(exc).__name__}: {exc}")

        return self._result(request_id, _tool_result(outcome))

    # ── Response builders ─────────────────────────────────────

    def _result(self, request_id: Any, payload: dict[str, Any]) -> dict[str, Any]:
        """Wrap a successful result with the fields this revision requires."""
        body = dict(payload)
        # Required by 2026-07-28; clients on earlier revisions ignore it.
        body.setdefault("resultType", "complete")
        meta = dict(body.get("_meta") or {})
        meta[META_SERVER_INFO] = SERVER_INFO
        body["_meta"] = meta
        return {"jsonrpc": "2.0", "id": request_id, "result": body}

    def _tool_error(self, request_id: Any, message: str) -> dict[str, Any]:
        """
        Report a tool execution failure.

        Returned as a successful JSON-RPC response carrying ``isError``, which is
        how the specification distinguishes "the tool ran and failed" from "the
        call never happened".
        """
        return self._result(
            request_id,
            {
                "content": [{"type": "text", "text": message}],
                "isError": True,
            },
        )

    def _error(self, request_id: Any, code: int, message: str) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": code, "message": message},
        }

    # ── Transport loop ────────────────────────────────────────

    async def serve(
        self,
        reader: asyncio.StreamReader | None = None,
        writer: Any = None,
    ) -> None:
        """
        Read newline-delimited JSON-RPC from stdin and write responses to stdout.

        Anything the server wants to log goes to stderr: stdout is the protocol
        channel, and a stray print would corrupt the stream.
        """
        if reader is None:
            reader = await _stdin_reader()
        out = writer if writer is not None else sys.stdout

        logger.info("mcp_stdio_serving", protocol=PROTOCOL_VERSION, tools=len(self.tools))

        while True:
            line = await reader.readline()
            if not line:
                break
            text = line.decode("utf-8", "replace").strip()
            if not text:
                continue

            try:
                message = json.loads(text)
            except json.JSONDecodeError:
                response = self._error(None, ERROR_PARSE, "Invalid JSON")
            else:
                maybe = await self.handle_message(message)
                if maybe is None:
                    continue
                response = maybe

            out.write(json.dumps(response, separators=(",", ":")) + "\n")
            out.flush()

        logger.info("mcp_stdio_closed")


def _tool_result(outcome: Any) -> dict[str, Any]:
    """
    Render a tool's return value as an MCP tool result.

    Structured data is placed in ``structuredContent`` and *also* serialized into
    a text block, which the specification recommends for backwards compatibility
    with clients that only read ``content``.
    """
    if isinstance(outcome, str):
        return {"content": [{"type": "text", "text": outcome}], "isError": False}

    serialized = json.dumps(outcome, indent=2, default=str)
    result: dict[str, Any] = {
        "content": [{"type": "text", "text": serialized}],
        "structuredContent": outcome,
        "isError": False,
    }

    # A governance refusal is surfaced as a tool error so the model sees that the
    # action did not happen, rather than reading a success-shaped payload.
    if isinstance(outcome, dict):
        status = str(outcome.get("status", "")).lower()
        if status in {"denied", "refused", "rejected"} or status in {
            "pending_approval",
            "awaiting_approval",
        }:
            result["isError"] = True
    return result


def _validate_against_schema(schema: dict[str, Any], arguments: dict[str, Any]) -> str | None:
    """
    Check arguments against the declared input schema.

    Deliberately minimal — required properties and primitive types only. The
    specification requires servers to validate inputs; pulling in a full JSON
    Schema implementation for schemas this shape would add a dependency without
    catching materially more real-world mistakes.
    """
    required = schema.get("required") or []
    for key in required:
        if key not in arguments:
            return f"missing required property {key!r}"

    properties = schema.get("properties") or {}
    type_map: dict[str, tuple[type, ...]] = {
        "string": (str,),
        "integer": (int,),
        "number": (int, float),
        "boolean": (bool,),
        "array": (list,),
        "object": (dict,),
    }
    for key, value in arguments.items():
        spec = properties.get(key)
        if not isinstance(spec, dict):
            continue
        declared = spec.get("type")
        if not isinstance(declared, str):
            continue
        expected = type_map.get(declared)
        if expected is None:
            continue
        # bool is a subclass of int in Python, so an explicit guard is needed to
        # stop True satisfying an integer parameter.
        if declared in {"integer", "number"} and isinstance(value, bool):
            return f"property {key!r} expects {declared}, got boolean"
        if not isinstance(value, expected):
            return f"property {key!r} expects {declared}, got {type(value).__name__}"
        choices = spec.get("enum")
        if isinstance(choices, list) and value not in choices:
            return f"property {key!r} must be one of {choices!r}"
    return None


async def _stdin_reader() -> asyncio.StreamReader:
    """Wrap stdin in an asyncio reader."""
    reader = asyncio.StreamReader()
    protocol = asyncio.StreamReaderProtocol(reader)
    await asyncio.get_running_loop().connect_read_pipe(lambda: protocol, sys.stdin)
    return reader


def main() -> None:
    """Entry point for ``qmesha-mcp`` and ``python -m qmesha.mcp_servers.stdio_server``."""
    # Structlog writes to stdout by default, which is the protocol channel here.
    import logging

    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    structlog.configure(
        logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
    )
    asyncio.run(StdioMCPServer().serve())


if __name__ == "__main__":
    main()
