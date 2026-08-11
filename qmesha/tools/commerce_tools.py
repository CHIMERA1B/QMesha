"""
Commerce Tools — Metered billing, revenue share, and payment orchestration.

Handles all financial operations within the QMesha ecosystem:
- Usage metering per service call
- Revenue share calculation (platform/provider/agent splits)
- Payment processing via x402 or Stripe
- Cost tracking and budget enforcement
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import structlog

from qmesha.config import settings

if TYPE_CHECKING:  # pragma: no cover - import cycle guard
    from qmesha.policy_engine import PolicyEngine

logger = structlog.get_logger(__name__)


# ═══════════════════════════════════════════════════════════════
# Revenue Share Configuration
# ═══════════════════════════════════════════════════════════════


@dataclass
class RevenueShareConfig:
    """Revenue split configuration."""

    platform_share: float = 0.10  # 10% to QMesha platform
    provider_share: float = 0.70  # 70% to service provider
    agent_share: float = 0.15  # 15% to referring agent
    treasury_share: float = 0.05  # 5% to community treasury


DEFAULT_REVENUE_SHARE = RevenueShareConfig()


# ═══════════════════════════════════════════════════════════════
# Usage Metering
# ═══════════════════════════════════════════════════════════════


@dataclass
class UsageRecord:
    """A single metered usage event."""

    record_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    service_id: str = ""
    caller_id: str = "qmesha-orchestrator"
    units: int = 1
    unit_cost_usd: float = 0.0
    total_cost_usd: float = 0.0
    timestamp: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "record_id": self.record_id,
            "service_id": self.service_id,
            "caller_id": self.caller_id,
            "units": self.units,
            "unit_cost_usd": self.unit_cost_usd,
            "total_cost_usd": self.total_cost_usd,
            "timestamp": self.timestamp,
        }


# In-memory ledger (production would use a database)
_usage_ledger: list[UsageRecord] = []
_budget_spent: dict[str, float] = {}  # caller_id -> total spent


class BudgetExceededError(RuntimeError):
    """
    Raised when metered spending is refused by the policy engine.

    Refusing loudly is deliberate. An exception forces the caller to handle a
    denied spend, whereas a warning-and-continue would let an agent exceed its
    budget while leaving a reassuring log line behind.
    """

    def __init__(self, message: str, decision: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.decision = decision or {}


async def meter_usage(
    service_id: str,
    units: int = 1,
    unit_cost_usd: float = 0.01,
    caller_id: str = "qmesha-orchestrator",
    metadata: dict[str, Any] | None = None,
    policy_engine: PolicyEngine | None = None,
) -> dict[str, Any]:
    """
    Record metered usage for a service call, subject to policy enforcement.

    Every spend is evaluated by the policy engine before it is written to the
    ledger. This is the enforcement point that makes QMesha's human-on-the-loop
    guarantee meaningful: if the engine denies the spend or requires approval
    that has not been granted, the usage is not recorded and the call raises.

    Args:
        service_id: Identifier of the service used.
        units: Number of units consumed.
        unit_cost_usd: Cost per unit in USD.
        caller_id: Identifier of the calling agent.
        metadata: Optional metadata about the usage.
        policy_engine: Engine to evaluate against. Defaults to the shared
            process-wide engine; injectable for testing.

    Returns:
        Usage record dict with totals.

    Raises:
        BudgetExceededError: If the policy engine denies the spend or requires
            human approval that has not been obtained.
    """
    from qmesha.policy_engine import PolicyAction, get_policy_engine

    total_cost = units * unit_cost_usd
    current_spend = _budget_spent.get(caller_id, 0.0)
    engine = policy_engine or get_policy_engine()

    decision = await engine.evaluate(
        action=PolicyAction.COMMERCE.value,
        estimated_cost_usd=total_cost,
        context={
            "service_id": service_id,
            "caller_id": caller_id,
            "cumulative_spend_usd": current_spend,
            "units": units,
            **(metadata or {}),
        },
    )

    if decision.requires_approval:
        approval = await engine.request_approval(
            action=PolicyAction.COMMERCE.value,
            description=(
                f"{caller_id} requests {units} unit(s) of {service_id} "
                f"at ${unit_cost_usd:.4f}/unit (${total_cost:.4f} total)"
            ),
            estimated_cost_usd=total_cost,
        )
        logger.warning(
            "usage_metering_awaiting_approval",
            caller_id=caller_id,
            service_id=service_id,
            total_cost=total_cost,
            approval_id=approval["approval_id"],
        )
        raise BudgetExceededError(
            f"Spend of ${total_cost:.4f} on {service_id!r} requires human "
            f"approval (request {approval['approval_id']}): {decision.reason}",
            decision.to_dict(),
        )

    if not decision.allowed:
        logger.warning(
            "usage_metering_denied",
            caller_id=caller_id,
            service_id=service_id,
            total_cost=total_cost,
            reason=decision.reason,
        )
        raise BudgetExceededError(
            f"Spend of ${total_cost:.4f} on {service_id!r} denied by policy: {decision.reason}",
            decision.to_dict(),
        )

    record = UsageRecord(
        service_id=service_id,
        caller_id=caller_id,
        units=units,
        unit_cost_usd=unit_cost_usd,
        total_cost_usd=total_cost,
        metadata=metadata or {},
    )

    _usage_ledger.append(record)
    _budget_spent[caller_id] = current_spend + total_cost

    logger.info(
        "usage_metered",
        record_id=record.record_id,
        service_id=service_id,
        total_cost=total_cost,
        cumulative_spend=_budget_spent[caller_id],
    )

    return record.to_dict()


# ═══════════════════════════════════════════════════════════════
# Revenue Share
# ═══════════════════════════════════════════════════════════════


async def calculate_revenue_share(
    usage: dict[str, Any],
    config: RevenueShareConfig | None = None,
    provider_address: str | None = None,
    agent_address: str | None = None,
) -> dict[str, Any]:
    """
    Calculate revenue share distribution for a usage event.

    Args:
        usage: Usage record dict from meter_usage.
        config: Optional custom revenue share configuration.
        provider_address: Optional provider wallet address.
        agent_address: Optional referring agent wallet address.

    Returns:
        Revenue share breakdown with amounts per party.
    """
    share_config = config or DEFAULT_REVENUE_SHARE
    total = usage.get("total_cost_usd", 0)

    distribution = {
        "total_revenue_usd": total,
        "platform": {
            "share": share_config.platform_share,
            "amount_usd": round(total * share_config.platform_share, 6),
        },
        "provider": {
            "share": share_config.provider_share,
            "amount_usd": round(total * share_config.provider_share, 6),
            "address": provider_address,
        },
        "agent": {
            "share": share_config.agent_share,
            "amount_usd": round(total * share_config.agent_share, 6),
            "address": agent_address,
        },
        "treasury": {
            "share": share_config.treasury_share,
            "amount_usd": round(total * share_config.treasury_share, 6),
        },
        "usage_record_id": usage.get("record_id"),
        "timestamp": datetime.now(UTC).isoformat(),
    }

    logger.info(
        "revenue_share_calculated",
        total=total,
        platform_amount=distribution["platform"]["amount_usd"],
        provider_amount=distribution["provider"]["amount_usd"],
    )

    return distribution


# ═══════════════════════════════════════════════════════════════
# Budget Management
# ═══════════════════════════════════════════════════════════════


async def get_budget_status(caller_id: str = "qmesha-orchestrator") -> dict[str, Any]:
    """
    Get current budget status for a caller.

    Args:
        caller_id: The caller to check budget for.

    Returns:
        Budget status with spent, remaining, and limits.
    """
    spent = _budget_spent.get(caller_id, 0.0)
    limit = settings.require_human_approval_above_usd

    return {
        "caller_id": caller_id,
        "total_spent_usd": round(spent, 6),
        "budget_limit_usd": limit,
        "remaining_usd": round(max(0, limit - spent), 6),
        "usage_count": sum(1 for r in _usage_ledger if r.caller_id == caller_id),
        "requires_approval": spent >= limit,
    }


async def get_usage_history(
    caller_id: str | None = None,
    service_id: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """
    Retrieve usage history with optional filters.

    Args:
        caller_id: Filter by caller.
        service_id: Filter by service.
        limit: Maximum records to return.

    Returns:
        List of usage records.
    """
    records = _usage_ledger

    if caller_id:
        records = [r for r in records if r.caller_id == caller_id]
    if service_id:
        records = [r for r in records if r.service_id == service_id]

    # Return most recent first
    return [r.to_dict() for r in reversed(records[-limit:])]


async def reset_budget(caller_id: str = "qmesha-orchestrator") -> dict[str, Any]:
    """Reset the budget counter for a caller (admin operation)."""
    previous = _budget_spent.get(caller_id, 0.0)
    _budget_spent[caller_id] = 0.0
    logger.info("budget_reset", caller_id=caller_id, previous_spend=previous)
    return {"caller_id": caller_id, "previous_spend_usd": previous, "status": "reset"}
