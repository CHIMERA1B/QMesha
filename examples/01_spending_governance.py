#!/usr/bin/env python3
"""
Spending governance.

Runs a series of spend requests through the policy engine to show what is permitted, what is
refused outright, and what is escalated for human approval.

Needs no credentials and makes no network calls: governance is policy and arithmetic,
evaluated before anything executes.

Two properties are worth watching for:

* An action breaching a hard limit is refused *without* also queueing an approval request,
  because the rules are ordered so that evaluation stops at the first denial.
* The cumulative rule catches spends that are individually permissible but collectively over
  budget, which a per-action limit alone cannot do.

Usage:
    python examples/01_spending_governance.py
"""

from __future__ import annotations

import asyncio

from qmesha.policy_engine import PolicyEngine, PolicyRule


async def main() -> None:
    # Thresholds are given explicitly so the demo does not depend on local
    # configuration. In normal use they come from QMESHA_* settings.
    engine = PolicyEngine(
        rules=[
            PolicyRule(
                rule_id="max_spend_per_action",
                action="*",
                condition="max_cost",
                threshold=10.00,
            ),
            PolicyRule(
                rule_id="cumulative_budget_ceiling",
                action="*",
                condition="cumulative_budget",
                threshold=12.00,
            ),
            PolicyRule(
                rule_id="require_approval_high_cost",
                action="*",
                condition="require_approval",
                threshold=5.00,
            ),
        ]
    )

    print("QMesha — spending governance\n")
    print("  Per-action limit:   $10.00")
    print("  Cumulative ceiling: $12.00")
    print("  Approval above:      $5.00\n")

    # Tracked by the caller and passed in as context, so that the engine itself
    # stays stateless with respect to who is spending.
    spent = 0.0

    # The $4.50 requests sit below both the per-action limit and the approval
    # threshold, so nothing stops them individually. Only the cumulative rule
    # catches the point at which they add up to more than the budget allows —
    # which is precisely what a per-action limit cannot do on its own.
    requests: list[tuple[str, float]] = [
        ("Above the per-action limit", 40.00),
        ("Above the approval threshold", 7.50),
        ("Small spend, running total $4.50", 4.50),
        ("Small spend, running total $9.00", 4.50),
        ("Small spend, would reach $13.50", 4.50),
    ]

    for description, amount in requests:
        decision = await engine.evaluate(
            action="tool_call",
            estimated_cost_usd=amount,
            context={"cumulative_spend_usd": spent, "description": description},
        )

        if decision.denied:
            verdict = "DENIED"
        elif decision.requires_approval:
            verdict = "ESCALATED"
        else:
            verdict = "ALLOWED"
            spent += amount  # only permitted spends reach the ledger

        print(f"  ${amount:>6,.2f}  {verdict:<10} {description}")
        if decision.reason:
            print(f"           {decision.reason}")

    print(f"\n  Recorded spend: ${spent:,.2f}")
    print(
        "  Denied and escalated requests are absent from this total. A refusal\n"
        "  must not consume budget, or a caller could exhaust an allowance with\n"
        "  actions that never ran."
    )

    pending = engine.get_pending_approvals()
    if pending:
        print(f"\n  Awaiting human decision: {len(pending)}")
        for item in pending:
            print(f"    {item.get('approval_id', '?')}  {item.get('reason', '')}")


if __name__ == "__main__":
    asyncio.run(main())
