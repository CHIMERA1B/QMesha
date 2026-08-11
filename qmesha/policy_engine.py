"""
QMesha Policy Engine — HOTL (Human-On-The-Loop) governance system.

Enforces spending limits, action policies, and human approval workflows.
All agent actions pass through the policy engine before execution.

Policies:
- Spending limits per action and cumulative
- Action type restrictions
- Human approval thresholds
- Rate limiting
- Blocklist/allowlist for services
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

import structlog

from qmesha.config import settings

logger = structlog.get_logger(__name__)


# ═══════════════════════════════════════════════════════════════
# Models
# ═══════════════════════════════════════════════════════════════


class PolicyAction(StrEnum):
    """Actions that the policy engine can govern."""

    SPEND = "spend"
    RESEARCH = "research"
    COMMERCE = "commerce"
    DEAL_SOURCING = "deal_sourcing"
    COUNCIL = "council"
    TOOL_DISCOVERY = "tool_discovery"
    SELF_IMPROVEMENT = "self_improvement"
    GENERAL = "general"
    EXTERNAL_API = "external_api"
    ESCROW = "escrow"


@dataclass
class PolicyDecision:
    """Result of a policy evaluation."""

    allowed: bool = True
    denied: bool = False
    requires_approval: bool = False
    reason: str = ""
    conditions: list[str] = field(default_factory=list)
    approval_id: str | None = None
    evaluated_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "denied": self.denied,
            "requires_approval": self.requires_approval,
            "reason": self.reason,
            "conditions": self.conditions,
            "evaluated_at": self.evaluated_at,
        }


@dataclass
class PolicyRule:
    """A single policy rule."""

    rule_id: str
    action: str  # Action type or "*" for all
    condition: str  # "max_cost", "rate_limit", "blocklist", "require_approval"
    threshold: float = 0.0
    blocklist: list[str] = field(default_factory=list)
    enabled: bool = True


# ═══════════════════════════════════════════════════════════════
# Policy Engine
# ═══════════════════════════════════════════════════════════════


class PolicyEngine:
    """
    HOTL Policy Engine for governing agent actions.

    Evaluates every action against configured policies before
    allowing execution. Supports:
    - Per-action spending limits
    - Cumulative budget tracking
    - Human approval workflows
    - Rate limiting
    - Service blocklists
    """

    def __init__(self, rules: list[PolicyRule] | None = None) -> None:
        self._rules = rules or self._default_rules()
        self._action_log: list[dict[str, Any]] = []
        self._pending_approvals: dict[str, dict[str, Any]] = {}
        logger.debug("policy_engine_initialized", rule_count=len(self._rules))

    async def evaluate(
        self,
        action: str,
        estimated_cost_usd: float = 0.0,
        context: dict[str, Any] | None = None,
    ) -> PolicyDecision:
        """
        Evaluate an action against all applicable policies.

        Args:
            action: The action type being attempted.
            estimated_cost_usd: Estimated cost of the action.
            context: Additional context for policy evaluation.

        Returns:
            PolicyDecision with allow/deny/approval-needed status.
        """
        ctx = context or {}

        # Check if HOTL is enabled
        if not settings.hotl_enabled:
            return PolicyDecision(allowed=True, reason="HOTL disabled")

        # Evaluate each applicable rule
        for rule in self._rules:
            if not rule.enabled:
                continue
            if rule.action != "*" and rule.action != action:
                continue

            decision = self._evaluate_rule(rule, action, estimated_cost_usd, ctx)
            if decision.denied or decision.requires_approval:
                logger.info(
                    "policy_triggered",
                    rule_id=rule.rule_id,
                    action=action,
                    decision="denied" if decision.denied else "approval_required",
                )
                return decision

        # All rules passed
        self._log_action(action, estimated_cost_usd, "allowed")
        return PolicyDecision(allowed=True, reason="All policies passed")

    async def request_approval(
        self,
        action: str,
        description: str,
        estimated_cost_usd: float = 0.0,
    ) -> dict[str, Any]:
        """
        Request human approval for an action.

        Args:
            action: The action requiring approval.
            description: Human-readable description.
            estimated_cost_usd: Estimated cost.

        Returns:
            Approval request details with ID.
        """
        import uuid

        approval_id = str(uuid.uuid4())

        self._pending_approvals[approval_id] = {
            "approval_id": approval_id,
            "action": action,
            "description": description,
            "estimated_cost_usd": estimated_cost_usd,
            "status": "pending",
            "requested_at": datetime.now(UTC).isoformat(),
        }

        logger.info("approval_requested", approval_id=approval_id, action=action)

        return self._pending_approvals[approval_id]

    async def grant_approval(self, approval_id: str) -> dict[str, Any]:
        """Grant a pending approval."""
        if approval_id not in self._pending_approvals:
            return {"status": "error", "error": "Approval not found"}

        self._pending_approvals[approval_id]["status"] = "approved"
        self._pending_approvals[approval_id]["approved_at"] = datetime.now(UTC).isoformat()
        logger.info("approval_granted", approval_id=approval_id)
        return self._pending_approvals[approval_id]

    async def deny_approval(self, approval_id: str, reason: str = "") -> dict[str, Any]:
        """Deny a pending approval."""
        if approval_id not in self._pending_approvals:
            return {"status": "error", "error": "Approval not found"}

        self._pending_approvals[approval_id]["status"] = "denied"
        self._pending_approvals[approval_id]["denied_at"] = datetime.now(UTC).isoformat()
        self._pending_approvals[approval_id]["denial_reason"] = reason
        logger.info("approval_denied", approval_id=approval_id, reason=reason)
        return self._pending_approvals[approval_id]

    def get_pending_approvals(self) -> list[dict[str, Any]]:
        """Get all pending approval requests."""
        return [v for v in self._pending_approvals.values() if v["status"] == "pending"]

    def get_action_log(self, limit: int = 50) -> list[dict[str, Any]]:
        """Get recent action log entries."""
        return self._action_log[-limit:]

    # ═══════════════════════════════════════════════════════════
    # Internal Methods
    # ═══════════════════════════════════════════════════════════

    def _evaluate_rule(
        self,
        rule: PolicyRule,
        action: str,
        cost: float,
        context: dict[str, Any],
    ) -> PolicyDecision:
        """Evaluate a single policy rule."""

        if rule.condition == "max_cost":
            if cost > rule.threshold:
                return PolicyDecision(
                    allowed=False,
                    denied=True,
                    reason=(
                        f"Cost ${cost:.4f} exceeds limit ${rule.threshold:.4f} "
                        f"for action '{action}'"
                    ),
                )

        elif rule.condition == "require_approval":
            if cost > rule.threshold:
                return PolicyDecision(
                    allowed=False,
                    requires_approval=True,
                    reason=(
                        f"Action '{action}' with cost ${cost:.4f} requires "
                        f"human approval (threshold: ${rule.threshold:.4f})"
                    ),
                )

        elif rule.condition == "blocklist":
            goal = context.get("goal", "")
            for blocked_term in rule.blocklist:
                if blocked_term.lower() in goal.lower():
                    return PolicyDecision(
                        allowed=False,
                        denied=True,
                        reason=f"Action blocked: contains restricted term '{blocked_term}'",
                    )

        elif rule.condition == "cumulative_budget":
            # Guards against the case a per-action limit cannot catch: many
            # individually-permissible spends adding up to an impermissible total.
            cumulative = float(context.get("cumulative_spend_usd", 0.0))
            if cumulative + cost > rule.threshold:
                return PolicyDecision(
                    allowed=False,
                    denied=True,
                    reason=(
                        f"Cumulative spend ${cumulative + cost:.4f} would exceed "
                        f"the budget ceiling ${rule.threshold:.4f} for "
                        f"'{action}' (already spent ${cumulative:.4f})"
                    ),
                )

        elif rule.condition == "rate_limit":
            # Check recent actions within time window
            recent_count = self._count_recent_actions(action, window_minutes=60)
            if recent_count >= rule.threshold:
                return PolicyDecision(
                    allowed=False,
                    denied=True,
                    reason=(
                        f"Rate limit exceeded: {recent_count}/{int(rule.threshold)} "
                        f"actions per hour for '{action}'"
                    ),
                )

        return PolicyDecision(allowed=True)

    def _count_recent_actions(self, action: str, window_minutes: int = 60) -> int:
        """Count recent actions within a time window."""
        cutoff = datetime.now(UTC) - timedelta(minutes=window_minutes)
        return sum(
            1
            for entry in self._action_log
            if entry.get("action") == action and entry.get("timestamp", "") > cutoff.isoformat()
        )

    def _log_action(self, action: str, cost: float, decision: str) -> None:
        """Log an action for rate limiting and audit."""
        self._action_log.append(
            {
                "action": action,
                "cost_usd": cost,
                "decision": decision,
                "timestamp": datetime.now(UTC).isoformat(),
            }
        )
        # Keep log bounded
        if len(self._action_log) > 10000:
            self._action_log = self._action_log[-5000:]

    @staticmethod
    def _default_rules() -> list[PolicyRule]:
        """
        Generate default policy rules from settings.

        Rules are ordered so that the strictest, cheapest checks run first.
        ``evaluate`` returns on the first rule that denies or escalates, so an
        action that breaches a hard limit is refused without also queuing an
        approval request for the same spend.
        """
        return [
            PolicyRule(
                rule_id="max_spend_per_action",
                action="*",
                condition="max_cost",
                threshold=settings.max_spend_per_action_usd,
            ),
            PolicyRule(
                rule_id="cumulative_budget_ceiling",
                action="*",
                condition="cumulative_budget",
                threshold=settings.max_cumulative_spend_usd,
            ),
            PolicyRule(
                rule_id="require_approval_high_cost",
                action="*",
                condition="require_approval",
                threshold=settings.require_human_approval_above_usd,
            ),
            PolicyRule(
                rule_id="rate_limit_commerce",
                action="commerce",
                condition="rate_limit",
                threshold=100,  # 100 commerce actions per hour
            ),
            PolicyRule(
                rule_id="rate_limit_escrow",
                action="escrow",
                condition="rate_limit",
                threshold=10,  # 10 escrow operations per hour
            ),
            PolicyRule(
                rule_id="blocklist_dangerous",
                action="*",
                condition="blocklist",
                blocklist=["delete_all", "drop_database", "rm -rf"],
            ),
        ]


# ═══════════════════════════════════════════════════════════════
# Shared Engine
# ═══════════════════════════════════════════════════════════════

_default_engine: PolicyEngine | None = None


def get_policy_engine() -> PolicyEngine:
    """
    Return the process-wide policy engine.

    A single shared instance is important rather than incidental: rate limits and
    the cumulative action log are only meaningful if every governed call is
    recorded in the same place. Components that construct their own engine would
    each enforce limits against their own private history, which would let an
    agent evade a ceiling by spreading spending across subsystems.
    """
    global _default_engine
    if _default_engine is None:
        _default_engine = PolicyEngine()
    return _default_engine


def reset_policy_engine() -> None:
    """Discard the shared engine, clearing its action log. Intended for tests."""
    global _default_engine
    _default_engine = None
