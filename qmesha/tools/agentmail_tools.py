"""
AgentMail Tools — Agent-to-agent communication via AgentMail API.

.. note::

   **Partially implemented.** The HTTP paths against the AgentMail API are real,
   but they are exercised only when ``QMESHA_AGENTMAIL_API_KEY`` is configured.
   Without a key these functions return locally simulated results marked
   ``"status": "simulated"`` so callers can tell the difference. The live paths
   are untested against the real service. See the feature status table in the
   README.

Provides structured messaging between QMesha agents and external agent systems
with inbox management, thread tracking, and delivery confirmation.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
import structlog

from qmesha.config import settings

logger = structlog.get_logger(__name__)


# ═══════════════════════════════════════════════════════════════
# AgentMail Client
# ═══════════════════════════════════════════════════════════════


class AgentMailClient:
    """HTTP client for the AgentMail API."""

    def __init__(self) -> None:
        self.base_url = settings.agentmail_base_url
        self.api_key = settings.agentmail_api_key
        self._client: httpx.AsyncClient | None = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                timeout=30.0,
            )
        return self._client

    async def close(self) -> None:
        if self._client and not self._client.is_closed:
            await self._client.aclose()

    async def request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        client = await self._get_client()
        response = await client.request(method, path, **kwargs)
        response.raise_for_status()
        payload: Any = response.json()
        if not isinstance(payload, dict):
            raise TypeError(f"AgentMail returned {type(payload).__name__}, expected an object")
        return payload


# Singleton client
_client = AgentMailClient()


# ═══════════════════════════════════════════════════════════════
# Public Tool Functions
# ═══════════════════════════════════════════════════════════════


async def create_agent_inbox(
    agent_name: str,
    domain: str = "qmesha.agentmail.to",
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Create a new agent inbox for receiving messages.

    Args:
        agent_name: Name identifier for the agent.
        domain: Email domain for the inbox.
        metadata: Optional metadata to attach to the inbox.

    Returns:
        Dict with inbox_id, address, and creation details.
    """
    if not settings.agentmail_api_key:
        logger.warning("agentmail_not_configured")
        return {
            "inbox_id": f"local-{uuid.uuid4().hex[:8]}",
            "address": f"{agent_name}@local.qmesha",
            "status": "simulated",
            "note": "AgentMail API key not configured. Using local simulation.",
        }

    try:
        result = await _client.request(
            "POST",
            "/inboxes",
            json={
                "username": agent_name,
                "domain": domain,
                "metadata": metadata or {},
            },
        )
        logger.info("inbox_created", agent_name=agent_name, inbox_id=result.get("id"))
        return {
            "inbox_id": result["id"],
            "address": result.get("address", f"{agent_name}@{domain}"),
            "status": "active",
            "created_at": datetime.now(UTC).isoformat(),
        }
    except httpx.HTTPError as e:
        logger.error("inbox_creation_failed", agent_name=agent_name, error=str(e))
        raise


async def send_agent_message(
    to_address: str,
    subject: str,
    body: str,
    from_agent: str = "qmesha-orchestrator",
    thread_id: str | None = None,
    attachments: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Send a message from one agent to another.

    Args:
        to_address: Recipient agent's inbox address.
        subject: Message subject line.
        body: Message body (supports markdown).
        from_agent: Sender agent identifier.
        thread_id: Optional thread ID for conversation tracking.
        attachments: Optional list of attachment objects.

    Returns:
        Dict with message_id, delivery status, and timestamp.
    """
    message_id = str(uuid.uuid4())

    if not settings.agentmail_api_key:
        logger.info("message_sent_simulated", to=to_address, subject=subject)
        return {
            "message_id": message_id,
            "status": "simulated",
            "to": to_address,
            "from": f"{from_agent}@local.qmesha",
            "subject": subject,
            "thread_id": thread_id or message_id,
            "timestamp": datetime.now(UTC).isoformat(),
        }

    try:
        result = await _client.request(
            "POST",
            "/messages",
            json={
                "to": to_address,
                "from": f"{from_agent}@qmesha.agentmail.to",
                "subject": subject,
                "body": body,
                "thread_id": thread_id,
                "attachments": attachments or [],
            },
        )
        logger.info("message_sent", message_id=result.get("id"), to=to_address)
        return {
            "message_id": result.get("id", message_id),
            "status": "delivered",
            "to": to_address,
            "from": f"{from_agent}@qmesha.agentmail.to",
            "subject": subject,
            "thread_id": result.get("thread_id", thread_id),
            "timestamp": datetime.now(UTC).isoformat(),
        }
    except httpx.HTTPError as e:
        logger.error("message_send_failed", to=to_address, error=str(e))
        raise


async def list_inbox_messages(
    inbox_id: str,
    limit: int = 20,
    unread_only: bool = False,
) -> list[dict[str, Any]]:
    """
    List messages in an agent's inbox.

    Args:
        inbox_id: The inbox identifier.
        limit: Maximum number of messages to return.
        unread_only: If True, only return unread messages.

    Returns:
        List of message dicts.
    """
    if not settings.agentmail_api_key:
        return []

    try:
        # Annotated explicitly: inferring from the first entry alone would make
        # this dict[str, int] and reject the string status filter below.
        params: dict[str, Any] = {"limit": limit}
        if unread_only:
            params["status"] = "unread"

        result = await _client.request(
            "GET",
            f"/inboxes/{inbox_id}/messages",
            params=params,
        )
        return _as_message_list(result.get("messages"))
    except httpx.HTTPError as e:
        logger.error("inbox_list_failed", inbox_id=inbox_id, error=str(e))
        return []


async def get_thread(thread_id: str) -> list[dict[str, Any]]:
    """
    Retrieve all messages in a conversation thread.

    Args:
        thread_id: The thread identifier.

    Returns:
        List of messages in chronological order.
    """
    if not settings.agentmail_api_key:
        return []

    try:
        result = await _client.request("GET", f"/threads/{thread_id}")
        return _as_message_list(result.get("messages"))
    except httpx.HTTPError as e:
        logger.error("thread_fetch_failed", thread_id=thread_id, error=str(e))
        return []


def _as_message_list(value: Any) -> list[dict[str, Any]]:
    """
    Coerce an API payload field into a list of message objects.

    A remote service can return whatever it likes, so entries that are not
    objects are dropped rather than passed on to callers that would then fail on
    attribute access.
    """
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]
