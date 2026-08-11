"""
Subscription Tools — Recurring billing and subscription management.

Handles subscription lifecycle for QMesha platform services:
- Create subscription intents
- Manage billing cycles
- Handle upgrades/downgrades
- Track subscription status
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog

from qmesha.config import settings

logger = structlog.get_logger(__name__)


# ═══════════════════════════════════════════════════════════════
# Subscription Plans
# ═══════════════════════════════════════════════════════════════


PLANS = {
    "free": {
        "name": "Free",
        "price_usd_monthly": 0,
        "limits": {
            "api_calls_per_day": 100,
            "agents_max": 3,
            "council_deliberations_per_day": 5,
            "storage_mb": 100,
        },
    },
    "pro": {
        "name": "Pro",
        "price_usd_monthly": 29,
        "limits": {
            "api_calls_per_day": 10000,
            "agents_max": 25,
            "council_deliberations_per_day": 100,
            "storage_mb": 5000,
        },
    },
    "enterprise": {
        "name": "Enterprise",
        "price_usd_monthly": 199,
        "limits": {
            "api_calls_per_day": -1,  # unlimited
            "agents_max": -1,
            "council_deliberations_per_day": -1,
            "storage_mb": 50000,
        },
    },
}

# In-memory subscription store (production would use database)
_subscriptions: dict[str, dict[str, Any]] = {}


# ═══════════════════════════════════════════════════════════════
# Public Functions
# ═══════════════════════════════════════════════════════════════


async def create_subscription_intent(
    user_id: str,
    plan_id: str,
    payment_method: str = "stripe",
) -> dict[str, Any]:
    """
    Create a subscription intent for a user.

    Args:
        user_id: The user/agent identifier.
        plan_id: Plan to subscribe to ("free", "pro", "enterprise").
        payment_method: Payment method ("stripe", "x402").

    Returns:
        Subscription intent with checkout details.
    """
    if plan_id not in PLANS:
        return {"status": "error", "error": f"Unknown plan: {plan_id}"}

    plan = PLANS[plan_id]
    intent_id = str(uuid.uuid4())

    # For free plan, activate immediately
    if plan["price_usd_monthly"] == 0:
        subscription = {
            "subscription_id": intent_id,
            "user_id": user_id,
            "plan_id": plan_id,
            "plan_name": plan["name"],
            "status": "active",
            "price_usd_monthly": 0,
            "limits": plan["limits"],
            "started_at": datetime.now(UTC).isoformat(),
            "expires_at": None,  # Never expires for free
        }
        _subscriptions[user_id] = subscription
        logger.info("subscription_activated", user_id=user_id, plan=plan_id)
        return subscription

    # For paid plans, create checkout session
    if payment_method == "stripe" and settings.stripe_api_key:
        checkout_url = await _create_stripe_checkout(user_id, plan_id, plan)
    else:
        checkout_url = f"https://pay.qmesha.io/checkout/{intent_id}"

    return {
        "intent_id": intent_id,
        "user_id": user_id,
        "plan_id": plan_id,
        "plan_name": plan["name"],
        "price_usd_monthly": plan["price_usd_monthly"],
        "status": "pending_payment",
        "checkout_url": checkout_url,
        "payment_method": payment_method,
        "created_at": datetime.now(UTC).isoformat(),
    }


async def get_subscription(user_id: str) -> dict[str, Any]:
    """
    Get the current subscription for a user.

    Args:
        user_id: The user/agent identifier.

    Returns:
        Current subscription details or free tier default.
    """
    if user_id in _subscriptions:
        return _subscriptions[user_id]

    # Default to free tier
    return {
        "subscription_id": None,
        "user_id": user_id,
        "plan_id": "free",
        "plan_name": "Free",
        "status": "active",
        "price_usd_monthly": 0,
        "limits": PLANS["free"]["limits"],
    }


async def check_limit(
    user_id: str,
    resource: str,
    requested_units: int = 1,
) -> dict[str, Any]:
    """
    Check if a user has remaining quota for a resource.

    Args:
        user_id: The user/agent identifier.
        resource: Resource type (e.g., "api_calls_per_day").
        requested_units: Number of units being requested.

    Returns:
        Dict with allowed status and remaining quota.
    """
    sub = await get_subscription(user_id)
    limits = sub.get("limits", PLANS["free"]["limits"])
    limit_value = limits.get(resource, 0)

    if limit_value == -1:  # Unlimited
        return {"allowed": True, "remaining": -1, "limit": -1}

    # In production, track actual usage in database
    # For now, always allow within limits
    return {
        "allowed": requested_units <= limit_value,
        "remaining": max(0, limit_value - requested_units),
        "limit": limit_value,
        "resource": resource,
    }


async def cancel_subscription(user_id: str) -> dict[str, Any]:
    """
    Cancel a user's subscription (downgrades to free at period end).

    Args:
        user_id: The user/agent identifier.

    Returns:
        Cancellation confirmation.
    """
    if user_id not in _subscriptions:
        return {"status": "not_found", "user_id": user_id}

    sub = _subscriptions[user_id]
    sub["status"] = "cancelling"
    sub["cancels_at"] = (datetime.now(UTC) + timedelta(days=30)).isoformat()

    logger.info("subscription_cancelled", user_id=user_id, plan=sub["plan_id"])

    return {
        "status": "cancelling",
        "user_id": user_id,
        "plan_id": sub["plan_id"],
        "cancels_at": sub["cancels_at"],
        "note": "Subscription will remain active until the end of the current billing period.",
    }


# ═══════════════════════════════════════════════════════════════
# Internal Helpers
# ═══════════════════════════════════════════════════════════════


async def _create_stripe_checkout(
    user_id: str,
    plan_id: str,
    plan: dict[str, Any],
) -> str:
    """Create a Stripe checkout session."""
    try:
        import stripe

        stripe.api_key = settings.stripe_api_key

        session = stripe.checkout.Session.create(
            mode="subscription",
            line_items=[
                {
                    "price_data": {
                        "currency": "usd",
                        "product_data": {"name": f"QMesha {plan['name']} Plan"},
                        "unit_amount": int(plan["price_usd_monthly"] * 100),
                        "recurring": {"interval": "month"},
                    },
                    "quantity": 1,
                }
            ],
            metadata={"user_id": user_id, "plan_id": plan_id},
            success_url="https://qmesha.io/subscription/success",
            cancel_url="https://qmesha.io/subscription/cancel",
        )
        # Stripe types `url` as optional, and it is genuinely absent for some
        # session states, so treat a missing URL as a failure rather than handing
        # a caller None where a link is expected.
        if not session.url:
            raise ValueError("Stripe session was created without a checkout URL")
        return str(session.url)
    except Exception as e:
        logger.warning("stripe_checkout_failed", error=str(e))
        return f"https://pay.qmesha.io/fallback/{user_id}/{plan_id}"
