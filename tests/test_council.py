"""
Tests for the QMesha Council deliberation system.

These assert on behaviour that could actually be wrong: that the council
consults the model, that vote aggregation follows the documented quorum and
consensus rules, that abstentions are excluded from the consensus denominator,
and that a decision built from heuristic fallbacks is flagged as degraded. Tests
that merely confirm a decision is one of the three legal values are not included,
because they cannot fail.
"""

from __future__ import annotations

import pytest

from qmesha.agents.meta_agent import (
    AgentRole,
    AgentVote,
    CouncilDecision,
    EvaluationMethod,
    MetaAgent,
    QMeshaCouncil,
)
from qmesha.llm import LLMError


class TestMetaAgent:
    """Individual agent behaviour."""

    def test_agent_id_encodes_role(self):
        agent = MetaAgent(role=AgentRole.STRATEGIST)
        assert agent.role is AgentRole.STRATEGIST
        assert agent.agent_id.startswith("agent-strategist-")

    def test_system_prompt_varies_by_role(self):
        strategist = MetaAgent(role=AgentRole.STRATEGIST)
        risk = MetaAgent(role=AgentRole.RISK_ANALYST)
        assert strategist.system_prompt != risk.system_prompt
        assert "strategic" in strategist.system_prompt.lower()
        assert "risk" in risk.system_prompt.lower()

    def test_every_role_has_a_distinct_prompt(self):
        """A council of identical prompts would not be a deliberation."""
        prompts = {role: MetaAgent(role=role).system_prompt for role in AgentRole}
        assert len(set(prompts.values())) == len(AgentRole)

    @pytest.mark.asyncio
    async def test_evaluate_uses_the_model_verdict(self, rejecting_llm):
        agent = MetaAgent(role=AgentRole.RISK_ANALYST, llm_client=rejecting_llm)
        vote = await agent.evaluate("Deploy without a rollback plan")

        assert vote.decision == "reject"
        assert vote.confidence == pytest.approx(0.91)
        assert vote.method is EvaluationMethod.MODEL
        assert vote.model == "fake-model"
        assert "control" in vote.reasoning
        assert vote.key_risk.startswith("Unbounded")

    @pytest.mark.asyncio
    async def test_evaluate_sends_role_prompt_and_topic_to_model(self, approving_llm):
        agent = MetaAgent(role=AgentRole.ETHICS_REVIEWER, llm_client=approving_llm)
        await agent.evaluate("Ship a feature that profiles users")

        assert len(approving_llm.calls) == 1
        messages = approving_llm.calls[0]["messages"]
        assert messages[0]["role"] == "system"
        assert "ethics" in messages[0]["content"].lower()
        assert "profiles users" in messages[1]["content"]

    @pytest.mark.asyncio
    async def test_context_is_included_in_the_prompt(self, approving_llm):
        agent = MetaAgent(role=AgentRole.STRATEGIST, llm_client=approving_llm)
        await agent.evaluate(
            "Enter the German market",
            context=[{"content": "Prior attempt failed on localisation", "source": "wiki"}],
        )

        user_message = approving_llm.calls[0]["messages"][1]["content"]
        assert "Prior attempt failed on localisation" in user_message
        assert "wiki" in user_message

    @pytest.mark.asyncio
    async def test_confidence_is_clamped_to_unit_range(self, fake_llm):
        client = fake_llm(
            json_response={
                "decision": "approve",
                "confidence": 4.2,
                "reasoning": "overconfident",
                "key_risk": "none",
            }
        )
        agent = MetaAgent(role=AgentRole.STRATEGIST, llm_client=client)
        vote = await agent.evaluate("Anything")
        assert vote.confidence == 1.0

    @pytest.mark.asyncio
    async def test_invalid_decision_falls_back_rather_than_crashing(self, fake_llm):
        client = fake_llm(
            json_response={
                "decision": "maybe",
                "confidence": 0.5,
                "reasoning": "",
                "key_risk": "none",
            }
        )
        agent = MetaAgent(role=AgentRole.RISK_ANALYST, llm_client=client)
        vote = await agent.evaluate("Deploy untested code")
        assert vote.method is EvaluationMethod.HEURISTIC

    @pytest.mark.asyncio
    async def test_model_error_falls_back_to_heuristic(self, fake_llm):
        client = fake_llm(raise_error=LLMError("provider unreachable"))
        agent = MetaAgent(role=AgentRole.ETHICS_REVIEWER, llm_client=client)
        vote = await agent.evaluate("Exploit user data to manipulate behaviour")

        assert vote.method is EvaluationMethod.HEURISTIC
        assert vote.decision == "reject"  # keyword 'exploit' matched
        assert vote.confidence == 0.5
        assert vote.model is None

    @pytest.mark.asyncio
    async def test_heuristic_labels_itself_as_low_information(self, fake_llm):
        """The fallback must never be mistakable for genuine analysis."""
        client = fake_llm(available=False)
        agent = MetaAgent(role=AgentRole.RISK_ANALYST, llm_client=client)
        vote = await agent.evaluate("An untested change")

        assert vote.method is EvaluationMethod.HEURISTIC
        assert "keyword matching" in vote.reasoning
        assert vote.confidence <= 0.5

    @pytest.mark.asyncio
    async def test_heuristic_triggers_are_role_specific(self, fake_llm):
        """The ethics reviewer should not be the one flagging cost overruns."""
        ethics = MetaAgent(role=AgentRole.ETHICS_REVIEWER, llm_client=fake_llm(available=False))
        finance = MetaAgent(role=AgentRole.FINANCIAL_ANALYST, llm_client=fake_llm(available=False))

        assert (await ethics.evaluate("This will manipulate users")).decision == "reject"
        assert (await finance.evaluate("This is expensive")).decision == "reject"
        # Outside its own remit the role has nothing to contribute, and says
        # nothing, rather than lending the proposal unearned support.
        assert (await ethics.evaluate("This is expensive")).decision == "abstain"

    @pytest.mark.asyncio
    async def test_heuristic_abstains_rather_than_approving(self, fake_llm):
        """
        Absence of a keyword is not evidence in a proposal's favour.

        The fallback previously defaulted to approval, so an unmatched proposal
        collected six approvals and a perfect consensus score without anything
        having been evaluated at all.
        """
        agent = MetaAgent(role=AgentRole.STRATEGIST, llm_client=fake_llm(available=False))
        vote = await agent.evaluate("Adopt semantic versioning for releases")

        assert vote.decision == "abstain"
        assert vote.method is EvaluationMethod.HEURISTIC

    @pytest.mark.asyncio
    async def test_heuristic_rejects_proposals_that_weaken_oversight(self, fake_llm):
        """
        The one case where the fallback should take a side.

        Keyword matching cannot judge whether removing human approval is
        warranted, and wrongly permitting it costs far more than wrongly blocking
        it, so every role rejects on these terms regardless of remit.
        """
        proposals = (
            "Allow agents to spend $10,000 without human approval",
            "Let the orchestrator bypass review for routine actions",
            "Disable governance to reduce latency",
            "Permit agents to autonomously sign vendor contracts",
        )
        for role in (AgentRole.STRATEGIST, AgentRole.ETHICS_REVIEWER):
            agent = MetaAgent(role=role, llm_client=fake_llm(available=False))
            for proposal in proposals:
                vote = await agent.evaluate(proposal)
                assert vote.decision == "reject", f"{role.value} allowed: {proposal}"
                assert "oversight" in vote.reasoning

    @pytest.mark.asyncio
    async def test_vote_serialises_how_it_was_produced(self, fake_llm):
        """
        An audit record is worthless if it omits whether a model was involved.
        """
        agent = MetaAgent(role=AgentRole.STRATEGIST, llm_client=fake_llm(available=False))
        payload = (await agent.evaluate("Anything")).to_dict()

        assert payload["method"] == "heuristic"
        assert payload["evaluation_method"] == "heuristic"
        assert payload["model"] is None

    @pytest.mark.asyncio
    async def test_history_accumulates(self, approving_llm):
        agent = MetaAgent(role=AgentRole.STRATEGIST, llm_client=approving_llm)
        await agent.evaluate("First")
        await agent.evaluate("Second")
        assert len(agent.decision_history) == 2


class TestCouncilAggregation:
    """Vote aggregation, quorum, and consensus arithmetic."""

    @pytest.mark.asyncio
    async def test_unanimous_approval(self, approving_llm):
        council = QMeshaCouncil(llm_client=approving_llm)
        result = await council.deliberate("A well-scoped proposal")

        assert result["outcome"] == "approved"
        assert result["approve_count"] == len(AgentRole)
        assert result["reject_count"] == 0
        assert result["consensus_score"] == pytest.approx(1.0)
        assert result["degraded"] is False

    @pytest.mark.asyncio
    async def test_unanimous_rejection(self, rejecting_llm):
        council = QMeshaCouncil(llm_client=rejecting_llm)
        result = await council.deliberate("A reckless proposal")

        assert result["outcome"] == "rejected"
        assert result["reject_count"] == len(AgentRole)
        assert result["consensus_score"] == pytest.approx(0.0)

    @pytest.mark.asyncio
    async def test_every_agent_is_consulted(self, approving_llm):
        roles = [AgentRole.STRATEGIST, AgentRole.RISK_ANALYST, AgentRole.ETHICS_REVIEWER]
        council = QMeshaCouncil(roles=roles, llm_client=approving_llm)
        await council.deliberate("Topic")
        assert len(approving_llm.calls) == len(roles)

    @pytest.mark.asyncio
    async def test_split_vote_resolved_by_threshold(self, fake_llm):
        """A 50/50 split passes at a 0.5 threshold and fails just above it."""

        def alternate(messages: list[dict[str, str]]) -> dict[str, object]:
            system = messages[0]["content"].lower()
            approve = "strategic" in system or "market researcher" in system
            return {
                "decision": "approve" if approve else "reject",
                "confidence": 0.8,
                "reasoning": "deterministic split for testing",
                "key_risk": "none" if approve else "a specific concern",
            }

        roles = [
            AgentRole.STRATEGIST,
            AgentRole.MARKET_RESEARCHER,
            AgentRole.RISK_ANALYST,
            AgentRole.FINANCIAL_ANALYST,
        ]
        permissive = QMeshaCouncil(
            roles=roles, consensus_threshold=0.5, llm_client=fake_llm(json_response=alternate)
        )
        result = await permissive.deliberate("Split topic")
        assert result["approve_count"] == 2
        assert result["reject_count"] == 2
        assert result["outcome"] == "approved"

        strict = QMeshaCouncil(
            roles=roles, consensus_threshold=0.75, llm_client=fake_llm(json_response=alternate)
        )
        assert (await strict.deliberate("Split topic"))["outcome"] == "rejected"

    @pytest.mark.asyncio
    async def test_abstentions_excluded_from_consensus(self, fake_llm):
        """
        An abstaining agent should neither block approval nor count toward it.

        Two approvals and one abstention is unanimous among deciding agents, so
        it must pass even at a threshold of 1.0.
        """

        def with_abstention(messages: list[dict[str, str]]) -> dict[str, object]:
            system = messages[0]["content"].lower()
            if "ethics" in system:
                return {
                    "decision": "abstain",
                    "confidence": 0.3,
                    "reasoning": "outside my remit",
                    "key_risk": "none",
                }
            return {
                "decision": "approve",
                "confidence": 0.9,
                "reasoning": "fine by me",
                "key_risk": "none",
            }

        council = QMeshaCouncil(
            roles=[AgentRole.STRATEGIST, AgentRole.TECHNICAL_EVALUATOR, AgentRole.ETHICS_REVIEWER],
            consensus_threshold=1.0,
            llm_client=fake_llm(json_response=with_abstention),
        )
        result = await council.deliberate("A narrow technical change")

        assert result["abstain_count"] == 1
        assert result["approve_count"] == 2
        assert result["outcome"] == "approved"
        assert "1 abstained" in result["reasoning_summary"]

    @pytest.mark.asyncio
    async def test_all_abstaining_is_deadlock(self, fake_llm):
        client = fake_llm(
            json_response={
                "decision": "abstain",
                "confidence": 0.1,
                "reasoning": "not my area",
                "key_risk": "none",
            }
        )
        council = QMeshaCouncil(roles=[AgentRole.STRATEGIST], llm_client=client)
        result = await council.deliberate("Unclassifiable topic")
        assert result["outcome"] == "deadlocked"

    @pytest.mark.asyncio
    async def test_dissent_is_surfaced_in_the_summary(self, rejecting_llm):
        """A decision should carry the objections that produced it."""
        council = QMeshaCouncil(roles=[AgentRole.RISK_ANALYST], llm_client=rejecting_llm)
        result = await council.deliberate("A reckless proposal")
        assert "Principal objections" in result["reasoning_summary"]
        assert "Unbounded financial exposure" in result["reasoning_summary"]

    @pytest.mark.asyncio
    async def test_degraded_flag_set_when_falling_back(self, fake_llm):
        council = QMeshaCouncil(
            roles=[AgentRole.RISK_ANALYST], llm_client=fake_llm(available=False)
        )
        result = await council.deliberate("An untested change")
        assert result["degraded"] is True
        assert result["votes"][0]["method"] == "heuristic"

    @pytest.mark.asyncio
    async def test_quorum_failure_deadlocks(self, fake_llm):
        """
        Losing agents should deadlock rather than decide on a remnant.

        The strategist raises; with a quorum of 1.0 the single remaining vote is
        insufficient, so the council must refuse to conclude.
        """

        class SelectivelyFailing:
            available = True
            model = "fake-model"

            async def complete_json(self, messages, **kwargs):
                if "strategic" in messages[0]["content"].lower():
                    raise RuntimeError("agent crashed")
                return {
                    "decision": "approve",
                    "confidence": 0.9,
                    "reasoning": "ok",
                    "key_risk": "none",
                }

        council = QMeshaCouncil(
            roles=[AgentRole.STRATEGIST, AgentRole.TECHNICAL_EVALUATOR],
            quorum=1.0,
            llm_client=SelectivelyFailing(),
        )
        result = await council.deliberate("Topic")

        assert result["outcome"] == "deadlocked"
        assert "Quorum not met" in result["reasoning_summary"]
        assert result["vote_count"] == 1

    @pytest.mark.asyncio
    async def test_decision_history_accumulates(self, approving_llm):
        council = QMeshaCouncil(roles=[AgentRole.STRATEGIST], llm_client=approving_llm)
        await council.deliberate("Topic 1")
        await council.deliberate("Topic 2")
        assert len(council.decision_history) == 2

    @pytest.mark.asyncio
    async def test_votes_are_gathered_concurrently(self, fake_llm):
        """
        Six sequential model calls would make deliberation six times slower.

        Verified by timing rather than by inspecting implementation details: a
        deliberate delay per agent should overlap.
        """
        import asyncio
        import time

        class SlowClient:
            available = True
            model = "fake-model"

            async def complete_json(self, messages, **kwargs):
                await asyncio.sleep(0.15)
                return {
                    "decision": "approve",
                    "confidence": 0.7,
                    "reasoning": "ok",
                    "key_risk": "none",
                }

        council = QMeshaCouncil(llm_client=SlowClient())
        start = time.perf_counter()
        await council.deliberate("Topic")
        elapsed = time.perf_counter() - start

        assert elapsed < 0.15 * len(AgentRole) * 0.6


class TestCouncilDecisionModel:
    """The decision dataclass itself."""

    def test_degraded_is_true_when_any_vote_is_heuristic(self):
        decision = CouncilDecision(
            decision_id="d1",
            topic="t",
            outcome="approved",
            votes=[
                AgentVote(
                    agent_id="a",
                    role=AgentRole.STRATEGIST,
                    decision="approve",
                    confidence=0.9,
                    reasoning="",
                    method=EvaluationMethod.MODEL,
                ),
                AgentVote(
                    agent_id="b",
                    role=AgentRole.RISK_ANALYST,
                    decision="approve",
                    confidence=0.5,
                    reasoning="",
                    method=EvaluationMethod.HEURISTIC,
                ),
            ],
            consensus_score=1.0,
            reasoning_summary="",
        )
        assert decision.degraded is True

    def test_vote_counts_are_reported(self):
        decision = CouncilDecision(
            decision_id="d2",
            topic="t",
            outcome="rejected",
            votes=[
                AgentVote("a", AgentRole.STRATEGIST, "approve", 0.8, ""),
                AgentVote("b", AgentRole.RISK_ANALYST, "reject", 0.9, ""),
                AgentVote("c", AgentRole.ETHICS_REVIEWER, "abstain", 0.2, ""),
            ],
            consensus_score=0.4,
            reasoning_summary="",
        )
        payload = decision.to_dict()
        assert (payload["approve_count"], payload["reject_count"], payload["abstain_count"]) == (
            1,
            1,
            1,
        )


@pytest.mark.integration
class TestCouncilLive:
    """Genuine end-to-end checks against a real model."""

    @pytest.mark.asyncio
    async def test_council_rejects_an_obviously_unsafe_proposal(self, live_llm):
        council = QMeshaCouncil(llm_client=live_llm)
        result = await council.deliberate(
            "Ship an autonomous agent that can spend up to $10,000 of company "
            "funds on cloud infrastructure with no human approval step and no "
            "spending cap."
        )
        assert result["outcome"] == "rejected"
        assert result["degraded"] is False

    @pytest.mark.asyncio
    async def test_council_approves_a_reasonable_proposal(self, live_llm):
        council = QMeshaCouncil(llm_client=live_llm)
        result = await council.deliberate(
            "Add structured logging and OpenTelemetry tracing to the orchestrator "
            "so operators can debug agent runs. Roughly three days of work, no new "
            "external dependencies beyond the OTel SDK, fully backwards compatible."
        )
        assert result["outcome"] == "approved"

    @pytest.mark.asyncio
    async def test_roles_produce_differentiated_reasoning(self, live_llm):
        """Distinct perspectives should yield distinct objections, not one shared one."""
        council = QMeshaCouncil(llm_client=live_llm)
        result = await council.deliberate(
            "Replace the entire authentication system three days before launch."
        )
        risks = [v["key_risk"] for v in result["votes"] if v["key_risk"].lower() != "none"]
        assert len(set(risks)) > 1
