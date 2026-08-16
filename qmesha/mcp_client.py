"""
QMesha MCP Client — Spec-compliant Model Context Protocol client.

Implements the two standard transports defined by the Model Context Protocol:

* **stdio** — newline-delimited JSON-RPC over the standard streams of a
  client-launched subprocess.
* **Streamable HTTP** — each JSON-RPC message is an HTTP POST to a single MCP
  endpoint; the reply is either a JSON object or a request-scoped SSE stream.

Targets protocol revision ``2026-07-28``. That revision removed protocol-level
sessions, removed the standalone GET stream, and replaced the ``initialize``
handshake with per-request metadata, so implementations written against earlier
revisions are not wire-compatible. Servers speaking revisions ``2025-03-26``
through ``2025-11-25`` are detected and handled by
:meth:`MCPClient._negotiate_legacy`, which performs the legacy ``initialize``
handshake and carries the assigned session identifier on later requests.

Why QMesha ships its own client rather than depending on an SDK: QMesha must
route every tool invocation through its policy engine before the call leaves the
process, and it needs the raw tool metadata to make discovery decisions. A thin,
auditable client keeps that control path explicit and keeps the dependency
surface small enough to vendor into constrained environments.
"""

from __future__ import annotations

import asyncio
import base64
import json
import uuid
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any

import httpx
import structlog

logger = structlog.get_logger(__name__)

PROTOCOL_VERSION = "2026-07-28"
LEGACY_PROTOCOL_VERSION = "2025-06-18"


def _client_version() -> str:
    """
    Version reported to servers during negotiation.

    Read from installed package metadata rather than restated as a literal, so
    it cannot drift from ``pyproject.toml``. Deliberately not imported from
    ``qmesha/__init__.py``: that module pulls in the orchestrator, and this
    client is useful on its own without paying for the LangGraph import.
    """
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("qmesha")
    except PackageNotFoundError:  # pragma: no cover - running from a source tree
        return "0.0.0+unknown"


CLIENT_INFO: dict[str, Any] = {"name": "qmesha", "version": _client_version()}
CLIENT_CAPABILITIES: dict[str, Any] = {}

META_PROTOCOL_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CLIENT_INFO = "io.modelcontextprotocol/clientInfo"
META_CLIENT_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"


def _with_request_meta(params: dict[str, Any]) -> dict[str, Any]:
    """
    Attach the per-request metadata this revision requires.

    Per the schema, ``_meta`` is a required member of ``RequestParams`` — it
    belongs inside ``params``, not at the top level of the JSON-RPC envelope, and
    it is required on every request because there is no handshake to establish it
    once. Both transports must apply it: a strict modern server rejects a request
    without it, and stdio is the transport local clients use.
    """
    enriched = dict(params)
    meta = dict(enriched.get("_meta") or {})
    meta.setdefault(META_PROTOCOL_VERSION, PROTOCOL_VERSION)
    meta.setdefault(META_CLIENT_INFO, CLIENT_INFO)
    meta.setdefault(META_CLIENT_CAPABILITIES, CLIENT_CAPABILITIES)
    enriched["_meta"] = meta
    return enriched


# JSON-RPC error codes. -32020 is allocated by the MCP specification; the
# remainder are standard JSON-RPC 2.0.
ERROR_METHOD_NOT_FOUND = -32601
ERROR_HEADER_MISMATCH = -32020

# Characters permitted in a header value without Base64 encoding, per RFC 9110:
# visible ASCII, space, and horizontal tab.
_SAFE_HEADER_MIN = 0x20
_SAFE_HEADER_MAX = 0x7E
_BASE64_SENTINEL_PREFIX = "=?base64?"
_BASE64_SENTINEL_SUFFIX = "?="


class MCPError(RuntimeError):
    """Base class for Model Context Protocol failures."""


class MCPProtocolError(MCPError):
    """
    A JSON-RPC level error: unknown tool, malformed request, or server fault.

    The specification distinguishes these from tool execution errors because a
    protocol error usually cannot be corrected by adjusting arguments.
    """

    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


class MCPToolExecutionError(MCPError):
    """
    A tool ran and failed, reported by the server as ``isError: true``.

    These carry actionable feedback (validation failures, upstream API errors)
    that a model can use to retry with corrected arguments, so callers may want
    to surface the message to the model rather than aborting.
    """


class MCPTransportError(MCPError):
    """The transport failed: process died, connection refused, timeout."""


def _encode_header_value(value: str) -> str:
    """
    Render a value for transmission in an HTTP header.

    Values that cannot be represented as plain ASCII, that carry leading or
    trailing whitespace, or that would be mistaken for the sentinel format are
    Base64-encoded using the specification's ``=?base64?...?=`` marker.
    """
    needs_encoding = (
        value != value.strip()
        or any(not (_SAFE_HEADER_MIN <= ord(ch) <= _SAFE_HEADER_MAX) for ch in value)
        or (value.startswith(_BASE64_SENTINEL_PREFIX) and value.endswith(_BASE64_SENTINEL_SUFFIX))
    )
    if not needs_encoding:
        return value
    encoded = base64.b64encode(value.encode("utf-8")).decode("ascii")
    return f"{_BASE64_SENTINEL_PREFIX}{encoded}{_BASE64_SENTINEL_SUFFIX}"


@dataclass(frozen=True)
class MCPTool:
    """A tool advertised by an MCP server."""

    name: str
    description: str = ""
    input_schema: dict[str, Any] = field(default_factory=dict)
    output_schema: dict[str, Any] | None = None
    title: str | None = None
    annotations: dict[str, Any] = field(default_factory=dict)
    server_id: str | None = None

    @property
    def qualified_name(self) -> str:
        """
        Name prefixed by server identifier.

        Tool names are only unique within a server, so any client aggregating
        several servers needs a disambiguation strategy. The specification
        explicitly warns that ``serverInfo.name`` is not a reliable
        discriminator, so QMesha uses its own configured server id.
        """
        return f"{self.server_id}.{self.name}" if self.server_id else self.name

    @classmethod
    def from_wire(cls, payload: dict[str, Any], server_id: str | None = None) -> MCPTool:
        return cls(
            name=payload["name"],
            description=payload.get("description", ""),
            input_schema=payload.get("inputSchema") or {},
            output_schema=payload.get("outputSchema"),
            title=payload.get("title"),
            annotations=payload.get("annotations") or {},
            server_id=server_id,
        )

    def header_params(self) -> dict[str, str]:
        """
        Extract parameters the server asked to be mirrored into HTTP headers.

        Servers may annotate input schema properties with ``x-mcp-header``.
        Clients are required to support this, and to reject tool definitions
        whose annotations violate the specification's constraints; validation
        lives in :func:`_validate_header_annotations`.
        """
        mapping: dict[str, str] = {}
        for prop_name, prop_schema in (self.input_schema.get("properties") or {}).items():
            if isinstance(prop_schema, dict) and "x-mcp-header" in prop_schema:
                mapping[prop_name] = str(prop_schema["x-mcp-header"])
        return mapping


def _validate_header_annotations(tool: MCPTool) -> str | None:
    """
    Check a tool's ``x-mcp-header`` annotations.

    Returns a reason string when the definition must be rejected, or ``None``
    when it is acceptable. Rejecting one malformed tool must not prevent the
    remaining tools from being used, so callers filter rather than raise.
    """
    seen: set[str] = set()
    properties = tool.input_schema.get("properties") or {}
    for prop_name, prop_schema in properties.items():
        if not isinstance(prop_schema, dict) or "x-mcp-header" not in prop_schema:
            continue
        header_name = prop_schema["x-mcp-header"]
        if not isinstance(header_name, str) or not header_name:
            return f"property {prop_name!r} has an empty x-mcp-header"
        if any(ch in header_name for ch in "\r\n") or not header_name.isprintable():
            return f"property {prop_name!r} has a control character in x-mcp-header"
        lowered = header_name.lower()
        if lowered in seen:
            return f"duplicate x-mcp-header value {header_name!r}"
        seen.add(lowered)
        # Only primitive types may be mirrored, and `number` is excluded
        # because float formatting is not round-trip safe across languages.
        declared = prop_schema.get("type")
        if declared not in {"string", "integer", "boolean"}:
            return (
                f"property {prop_name!r} has x-mcp-header but type {declared!r}; "
                "only string, integer, and boolean may be mirrored"
            )
    return None


@dataclass
class MCPToolResult:
    """The outcome of a ``tools/call`` request."""

    content: list[dict[str, Any]] = field(default_factory=list)
    structured_content: Any = None
    is_error: bool = False

    @property
    def text(self) -> str:
        """Concatenate the textual content blocks, which is what models consume."""
        return "\n".join(
            item.get("text", "") for item in self.content if item.get("type") == "text"
        ).strip()

    def to_dict(self) -> dict[str, Any]:
        return {
            "content": self.content,
            "structured_content": self.structured_content,
            "is_error": self.is_error,
            "text": self.text,
        }


class MCPTransport:
    """Interface shared by the stdio and Streamable HTTP transports."""

    async def request(self, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        raise NotImplementedError

    async def close(self) -> None:
        raise NotImplementedError


class StdioTransport(MCPTransport):
    """
    JSON-RPC over the standard streams of a client-launched subprocess.

    The framing is newline-delimited JSON. The subprocess is started lazily on
    first use and reused for subsequent requests, since process startup usually
    dominates the cost of a stdio tool call.
    """

    def __init__(
        self,
        command: list[str],
        env: dict[str, str] | None = None,
        cwd: str | None = None,
    ) -> None:
        if not command:
            raise ValueError("A stdio MCP server requires a non-empty command")
        self.command = command
        self.env = env
        self.cwd = cwd
        self._process: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        # Era is a property of the server, not of a request, so it is probed once
        # and cached for the lifetime of the process. None means "not yet probed".
        self._legacy_negotiated: bool | None = None
        self._legacy_protocol_version: str | None = None

    async def _ensure_process(self) -> asyncio.subprocess.Process:
        if self._process is not None and self._process.returncode is None:
            return self._process
        try:
            self._process = await asyncio.create_subprocess_exec(
                *self.command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=self.env,
                cwd=self.cwd,
            )
        except (OSError, FileNotFoundError) as exc:
            raise MCPTransportError(
                f"Could not start MCP server {self.command[0]!r}: {exc}"
            ) from exc
        logger.debug("mcp_stdio_started", command=self.command[0])
        return self._process

    async def request(self, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        """
        Send one JSON-RPC request, negotiating the server's era on first use.

        The specification's stdio backward-compatibility rule is to probe with
        ``server/discover`` and fall back to the legacy ``initialize`` handshake on
        any error that is not a recognized modern error.
        """
        if self._legacy_negotiated is None and method not in {"server/discover", "initialize"}:
            await self._detect_era(timeout)
        return await self._send(method, params, timeout)

    async def _detect_era(self, timeout: float) -> None:
        """Probe once with ``server/discover``, falling back to ``initialize``."""
        try:
            message = await self._send("server/discover", {}, timeout)
        except MCPTransportError:
            # A transport failure says nothing about the server's era, so leave it
            # undetermined rather than caching a wrong answer.
            raise
        if "error" not in message:
            self._legacy_negotiated = False
            logger.debug("mcp_stdio_era", era="modern", via="server/discover")
            return

        # An error to the probe means discovery is unimplemented, which suggests a
        # legacy server. The handshake below confirms or refutes that.
        logger.debug("mcp_stdio_era_probe_failed", error=message.get("error"))
        try:
            handshake = await self._send(
                "initialize",
                {
                    "protocolVersion": LEGACY_PROTOCOL_VERSION,
                    "capabilities": CLIENT_CAPABILITIES,
                    "clientInfo": CLIENT_INFO,
                },
                timeout,
            )
        except MCPTransportError:
            raise
        if "error" in handshake:
            # Neither probe is supported, which is not fatal. The specification makes
            # server/discover optional *for clients* precisely because any RPC may be
            # invoked inline, and a minimal server may implement only the tools/*
            # methods. Assume modern semantics and let the real request decide.
            self._legacy_negotiated = False
            logger.debug(
                "mcp_stdio_era",
                era="modern",
                via="assumed",
                discover_error=message.get("error"),
                initialize_error=handshake.get("error"),
            )
            return
        self._legacy_negotiated = True
        result = handshake.get("result") or {}
        self._legacy_protocol_version = result.get("protocolVersion")
        logger.info(
            "mcp_stdio_era",
            era="legacy",
            protocol=self._legacy_protocol_version,
        )
        # Legacy servers expect an initialized notification after the handshake.
        await self._notify("notifications/initialized", {})

    async def _notify(self, method: str, params: dict[str, Any]) -> None:
        """Send a notification, which by definition receives no response."""
        async with self._lock:
            process = await self._ensure_process()
            if process.stdin is None:  # pragma: no cover
                return
            payload = {"jsonrpc": "2.0", "method": method, "params": params}
            line = json.dumps(payload, separators=(",", ":")) + "\n"
            with suppress(BrokenPipeError, ConnectionResetError):
                process.stdin.write(line.encode("utf-8"))
                await process.stdin.drain()

    async def _send(self, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        # Serialize access: request and response are correlated by id, but
        # interleaving writes on a single pipe would still be unsafe.
        async with self._lock:
            process = await self._ensure_process()
            if process.stdin is None or process.stdout is None:  # pragma: no cover
                raise MCPTransportError("MCP subprocess has no usable pipes")

            request_id = str(uuid.uuid4())
            payload = {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                # Legacy servers established context through the handshake and do
                # not expect per-request metadata; modern servers require it.
                "params": params if self._legacy_negotiated else _with_request_meta(params),
            }
            line = json.dumps(payload, separators=(",", ":")) + "\n"
            try:
                process.stdin.write(line.encode("utf-8"))
                await process.stdin.drain()
            except (BrokenPipeError, ConnectionResetError) as exc:
                raise MCPTransportError(f"MCP server closed its input: {exc}") from exc

            deadline = asyncio.get_running_loop().time() + timeout
            while True:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise MCPTransportError(f"MCP request {method!r} timed out after {timeout}s")
                try:
                    raw = await asyncio.wait_for(process.stdout.readline(), timeout=remaining)
                except TimeoutError as exc:
                    raise MCPTransportError(
                        f"MCP request {method!r} timed out after {timeout}s"
                    ) from exc
                if not raw:
                    stderr = b""
                    if process.stderr is not None:
                        with suppress(Exception):
                            stderr = await asyncio.wait_for(process.stderr.read(2048), timeout=1.0)
                    raise MCPTransportError(
                        "MCP server exited unexpectedly"
                        + (f": {stderr.decode('utf-8', 'replace')}" if stderr else "")
                    )
                text = raw.decode("utf-8", "replace").strip()
                if not text:
                    continue
                try:
                    message = json.loads(text)
                except json.JSONDecodeError:
                    # Servers occasionally emit diagnostics on stdout. Skip
                    # anything that is not valid JSON rather than failing.
                    logger.debug("mcp_stdio_skipped_noise", line=text[:200])
                    continue
                if not isinstance(message, dict):
                    # Valid JSON but not a JSON-RPC object, so it is noise of the
                    # same kind as an unparseable line.
                    logger.debug("mcp_stdio_skipped_non_object", line=text[:200])
                    continue
                # Ignore notifications and responses to other requests.
                if message.get("id") != request_id:
                    continue
                return message

    async def close(self) -> None:
        if self._process is None or self._process.returncode is not None:
            return
        with suppress(ProcessLookupError):
            self._process.terminate()
        with suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._process.wait(), timeout=5.0)
        if self._process.returncode is None:  # pragma: no cover - stubborn child
            with suppress(ProcessLookupError):
                self._process.kill()
        self._process = None


class StreamableHTTPTransport(MCPTransport):
    """
    JSON-RPC over HTTP POST to a single MCP endpoint.

    Each request is an independent POST. The server chooses per request whether
    to answer with a single JSON object or an SSE stream carrying progress
    notifications followed by the final response, and clients must support both.
    """

    def __init__(
        self,
        url: str,
        headers: dict[str, str] | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.url = url
        self.extra_headers = headers or {}
        self._client = client
        self._owns_client = client is None
        self._legacy_session_id: str | None = None
        self._protocol_version = PROTOCOL_VERSION

    def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(60.0))
        return self._client

    def _build_headers(self, method: str, params: dict[str, Any]) -> dict[str, str]:
        """
        Assemble the required request metadata headers.

        The transport mirrors selected body fields into headers so that proxies
        can route without parsing bodies. Servers validate that the mirrored
        values match the body and reject mismatches, so these are derived from
        the same values that go into the payload.
        """
        headers: dict[str, str] = {
            "Content-Type": "application/json",
            # Both response shapes are permitted, so both must be accepted.
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": self._protocol_version,
            "Mcp-Method": method,
            **self.extra_headers,
        }
        name = params.get("name") or params.get("uri")
        if isinstance(name, str) and name:
            headers["Mcp-Name"] = _encode_header_value(name)
        if self._legacy_session_id:
            headers["Mcp-Session-Id"] = self._legacy_session_id
        return headers

    def _build_body(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        # Modern revisions carry protocol metadata per request rather than
        # establishing it once through a handshake. It belongs inside `params`:
        # the schema declares `_meta` as a required member of `RequestParams`.
        modern = self._protocol_version == PROTOCOL_VERSION
        return {
            "jsonrpc": "2.0",
            "id": str(uuid.uuid4()),
            "method": method,
            "params": _with_request_meta(params) if modern else params,
        }

    async def request(self, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        client = self._ensure_client()
        body = self._build_body(method, params)
        headers = self._build_headers(method, params)

        try:
            response = await client.post(self.url, json=body, headers=headers, timeout=timeout)
        except httpx.HTTPError as exc:
            raise MCPTransportError(f"MCP request to {self.url} failed: {exc}") from exc

        # A 400 from a server that predates this revision may be a version
        # complaint rather than a malformed request, so try to negotiate down once.
        if (
            response.status_code == 400
            and self._protocol_version == PROTOCOL_VERSION
            and await self._negotiate_legacy(response, client, timeout)
        ):
            return await self.request(method, params, timeout)

        content_type = response.headers.get("content-type", "")
        if "text/event-stream" in content_type:
            return await self._read_sse_response(response, body["id"])

        if response.status_code >= 400:
            detail = response.text[:500]
            # A modern server returns a JSON-RPC error body; surface its code.
            with suppress(json.JSONDecodeError):
                parsed = response.json()
                if isinstance(parsed, dict) and "error" in parsed:
                    return parsed
            raise MCPTransportError(f"MCP endpoint returned HTTP {response.status_code}: {detail}")

        try:
            payload = response.json()
        except json.JSONDecodeError as exc:
            raise MCPProtocolError(
                f"MCP endpoint returned non-JSON body: {response.text[:200]}"
            ) from exc
        if not isinstance(payload, dict):
            raise MCPProtocolError(f"Expected a JSON-RPC object, got {type(payload).__name__}")
        return payload

    async def _negotiate_legacy(
        self,
        response: httpx.Response,
        client: httpx.AsyncClient,
        timeout: float,
    ) -> bool:
        """
        Detect a pre-2026 server and complete its ``initialize`` handshake.

        A modern server also uses HTTP 400 for unsupported-version and
        header-validation failures, so the body must be inspected before
        concluding the server is legacy. Only an unrecognized body justifies
        falling back.
        """
        with suppress(json.JSONDecodeError):
            parsed = response.json()
            if isinstance(parsed, dict) and "error" in parsed:
                # Recognized modern error: do not fall back.
                return False

        logger.info("mcp_falling_back_to_legacy", url=self.url)
        init_body = {
            "jsonrpc": "2.0",
            "id": str(uuid.uuid4()),
            "method": "initialize",
            "params": {
                "protocolVersion": LEGACY_PROTOCOL_VERSION,
                "capabilities": CLIENT_CAPABILITIES,
                "clientInfo": CLIENT_INFO,
            },
        }
        try:
            init_response = await client.post(
                self.url,
                json=init_body,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                },
                timeout=timeout,
            )
        except httpx.HTTPError as exc:
            raise MCPTransportError(f"Legacy MCP initialize failed: {exc}") from exc

        if init_response.status_code >= 400:
            raise MCPTransportError(
                f"Legacy MCP initialize returned HTTP {init_response.status_code}"
            )

        self._protocol_version = LEGACY_PROTOCOL_VERSION
        session_id = init_response.headers.get("mcp-session-id")
        if session_id:
            self._legacy_session_id = session_id

        # Legacy servers expect notifications/initialized before further calls.
        with suppress(httpx.HTTPError):
            notify_headers = {
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            }
            if self._legacy_session_id:
                notify_headers["Mcp-Session-Id"] = self._legacy_session_id
            await client.post(
                self.url,
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                headers=notify_headers,
                timeout=timeout,
            )
        return True

    async def _read_sse_response(self, response: httpx.Response, request_id: str) -> dict[str, Any]:
        """
        Consume an SSE response stream and return the final JSON-RPC response.

        Progress and logging notifications may precede the response; comment
        lines beginning with a colon are keep-alives and carry no data.
        """
        buffer: list[str] = []
        async for raw_line in response.aiter_lines():
            line = raw_line.rstrip("\r")
            if line.startswith(":"):
                continue  # keep-alive comment
            if not line:
                message = self._parse_sse_event(buffer)
                buffer = []
                if message is None:
                    continue
                if message.get("id") == request_id or "error" in message:
                    return message
                logger.debug("mcp_sse_notification", method=message.get("method"))
                continue
            if line.startswith("data:"):
                buffer.append(line[5:].lstrip())

        # Stream ended without a terminating blank line; try the remainder.
        message = self._parse_sse_event(buffer)
        if message is not None:
            return message
        raise MCPProtocolError("MCP SSE stream closed before returning a response")

    @staticmethod
    def _parse_sse_event(buffer: list[str]) -> dict[str, Any] | None:
        if not buffer:
            return None
        payload = "\n".join(buffer).strip()
        if not payload:
            return None
        try:
            parsed = json.loads(payload)
        except json.JSONDecodeError:
            logger.debug("mcp_sse_unparseable", payload=payload[:200])
            return None
        return parsed if isinstance(parsed, dict) else None

    async def close(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
        self._client = None


class MCPClient:
    """
    A client for a single MCP server.

    Args:
        server_id: Local identifier, used to disambiguate tool names when
            aggregating multiple servers.
        transport: A configured transport instance.
        default_timeout: Per-request timeout in seconds. The specification
            directs clients to implement timeouts for tool calls.

    Example:
        >>> transport = StdioTransport(["uvx", "mcp-server-time"])
        >>> async with MCPClient("time", transport) as client:
        ...     tools = await client.list_tools()
        ...     result = await client.call_tool("get_current_time", {})
    """

    def __init__(
        self,
        server_id: str,
        transport: MCPTransport,
        default_timeout: float = 60.0,
    ) -> None:
        self.server_id = server_id
        self.transport = transport
        self.default_timeout = default_timeout
        self._tool_cache: list[MCPTool] | None = None

    async def __aenter__(self) -> MCPClient:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def close(self) -> None:
        await self.transport.close()

    @staticmethod
    def _unwrap(message: dict[str, Any]) -> dict[str, Any]:
        """Return a JSON-RPC result, converting an error object into an exception."""
        if "error" in message:
            error = message["error"] or {}
            code = error.get("code")
            text = error.get("message", "unknown error")
            if code == ERROR_METHOD_NOT_FOUND:
                raise MCPProtocolError(f"Server does not implement the method: {text}", code)
            raise MCPProtocolError(f"MCP error {code}: {text}", code)
        result = message.get("result")
        if not isinstance(result, dict):
            raise MCPProtocolError("MCP response contained no result object")
        return result

    async def list_tools(
        self, use_cache: bool = True, timeout: float | None = None
    ) -> list[MCPTool]:
        """
        Enumerate the tools this server exposes, following pagination.

        Tool definitions carrying invalid ``x-mcp-header`` annotations are
        excluded with a warning, as required, so that one malformed definition
        does not render the remaining tools unusable.
        """
        if use_cache and self._tool_cache is not None:
            return self._tool_cache

        tools: list[MCPTool] = []
        cursor: str | None = None
        while True:
            params: dict[str, Any] = {}
            if cursor:
                params["cursor"] = cursor
            message = await self.transport.request(
                "tools/list", params, timeout or self.default_timeout
            )
            result = self._unwrap(message)
            for payload in result.get("tools", []):
                if not isinstance(payload, dict) or "name" not in payload:
                    continue
                tool = MCPTool.from_wire(payload, server_id=self.server_id)
                rejection = _validate_header_annotations(tool)
                if rejection:
                    logger.warning(
                        "mcp_tool_rejected",
                        server_id=self.server_id,
                        tool=tool.name,
                        reason=rejection,
                    )
                    continue
                tools.append(tool)
            cursor = result.get("nextCursor")
            if not cursor:
                break

        self._tool_cache = tools
        logger.info("mcp_tools_listed", server_id=self.server_id, count=len(tools))
        return tools

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        timeout: float | None = None,
        raise_on_tool_error: bool = False,
    ) -> MCPToolResult:
        """
        Invoke a tool.

        Args:
            name: Tool name as advertised by the server, unqualified.
            arguments: Tool arguments, validated server-side against its schema.
            timeout: Override the default per-request timeout.
            raise_on_tool_error: Raise :class:`MCPToolExecutionError` when the
                server reports ``isError``. The default returns the result so
                that callers can feed the message back to a model for
                self-correction, which is the behaviour the specification
                intends for execution errors.
        """
        params: dict[str, Any] = {"name": name, "arguments": arguments or {}}
        message = await self.transport.request(
            "tools/call", params, timeout or self.default_timeout
        )
        result = self._unwrap(message)

        content = result.get("content")
        tool_result = MCPToolResult(
            content=content if isinstance(content, list) else [],
            structured_content=result.get("structuredContent"),
            is_error=bool(result.get("isError", False)),
        )
        # Auditability is a client obligation under the specification, and it is
        # also what makes QMesha's spending records trustworthy.
        logger.info(
            "mcp_tool_called",
            server_id=self.server_id,
            tool=name,
            is_error=tool_result.is_error,
        )
        if tool_result.is_error and raise_on_tool_error:
            raise MCPToolExecutionError(
                tool_result.text or f"Tool {name!r} reported an execution error"
            )
        return tool_result

    def invalidate_tool_cache(self) -> None:
        """Drop cached tool definitions, forcing the next listing to re-fetch."""
        self._tool_cache = None


def build_transport(config: dict[str, Any]) -> MCPTransport:
    """
    Construct a transport from a declarative server configuration.

    Two shapes are accepted, matching how MCP servers are conventionally
    declared in configuration files::

        {"command": ["uvx", "mcp-server-time"]}          # stdio
        {"url": "https://example.com/mcp"}               # Streamable HTTP
    """
    if config.get("url"):
        return StreamableHTTPTransport(url=config["url"], headers=config.get("headers"))
    command = config.get("command")
    if command:
        if isinstance(command, str):
            command = [command, *config.get("args", [])]
        return StdioTransport(command=list(command), env=config.get("env"), cwd=config.get("cwd"))
    raise ValueError("An MCP server configuration requires either 'url' or 'command'")


async def discover_tools(
    servers: dict[str, dict[str, Any]],
    timeout: float = 30.0,
) -> list[MCPTool]:
    """
    List tools across several MCP servers concurrently.

    A server that fails to respond is logged and skipped rather than aborting
    discovery, since an agent should still be able to work with the tools that
    are reachable.
    """

    async def one(server_id: str, config: dict[str, Any]) -> list[MCPTool]:
        client = MCPClient(server_id, build_transport(config), default_timeout=timeout)
        try:
            return await client.list_tools()
        except MCPError as exc:
            logger.warning("mcp_discovery_failed", server_id=server_id, error=str(exc))
            return []
        finally:
            await client.close()

    results = await asyncio.gather(
        *(one(sid, cfg) for sid, cfg in servers.items()), return_exceptions=True
    )
    tools: list[MCPTool] = []
    for result in results:
        if isinstance(result, list):
            tools.extend(result)
    return tools
