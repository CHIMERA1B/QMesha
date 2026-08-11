"""
QMesha Meta-Agent & Council — Multi-agent deliberation system.

The QMeshaCouncil convenes several role-specialized agents, each of which forms an
independent judgement on a proposal, and aggregates their votes under explicit
quorum and consensus rules.

Deliberation is model-backed. Each agent issues its own language model call using
a role-specific system prompt and returns a structured verdict, so the roles
genuinely reason from different perspectives rather than applying shared logic.
Because a council fans out one call per role, votes are gathered concurrently.

When no model credential is configured, agents fall back to a transparent
keyword heuristic. The fallback exists so that the platform remains testable and
inspectable without model access; it is deliberately conspicuous. Every vote
records which evaluation mode produced it in ``AgentVote.method``, and any
decision containing heuristic votes is flagged in the council's output. A
heuristic vote is not a substitute for reasoning and should not be treated as one.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

import structlog

from qmesha.config import settings
from qmesha.llm import LLMClient, LLMError, get_llm_client

logger = structlog.get_logger(__name__)


# ═══════════════════════════════════════════════════════════════
# Agent Roles
# ═══════════════════════════════════════════════════════════════


class AgentRole(StrEnum):
    """Specialized roles within the QMesha Council."""

    STRATEGIST = "strategist"
    RISK_ANALYST = "risk_analyst"
    MARKET_RESEARCHER = "market_researcher"
    TECHNICAL_EVALUATOR = "technical_evaluator"
    ETHICS_REVIEWER = "ethics_reviewer"
    FINANCIAL_ANALYST = "financial_analyst"


class EvaluationMethod(StrEnum):
    """How a vote was produced. Recorded so that decisions remain auditable."""

    MODEL = "model"
    HEURISTIC = "heuristic"


# The schema every agent's verdict must satisfy. Constraining the model to this
# shape keeps the council's control flow deterministic: outcomes are computed
# from typed fields rather than parsed out of prose.
VOTE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "decision": {
            "type": "string",
            "enum": ["approve", "reject", "abstain"],
            "description": "The vote. Abstain only if the proposal is outside your remit.",
        },
        "confidence": {
            "type": "number",
            "description": "Confidence in this vote, from 0.0 to 1.0.",
        },
        "reasoning": {
            "type": "string",
            "description": (
                "Two to four sentences justifying the vote from your role's "
                "perspective, citing the specific concern or merit that decided it."
            ),
        },
        "key_risk": {
            "type": "string",
            "description": (
                "The single most significant risk or caveat you identified, or "
                "'none' if you identified none."
            ),
        },
    },
    "required": ["decision", "confidence", "reasoning", "key_risk"],
}


# ═══════════════════════════════════════════════════════════════
# Data Models
# ═══════════════════════════════════════════════════════════════


@dataclass
class AgentVote:
    """A single agent's vote on a council decision."""

    agent_id: str
    role: AgentRole
    decision: str  # "approve", "reject", "abstain"
    confidence: float  # 0.0 to 1.0
    reasoning: str
    key_risk: str = "none"
    method: EvaluationMethod = EvaluationMethod.MODEL
    model: str | None = None
    timestamp: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "role": self.role.value,
            "decision": self.decision,
            "confidence": self.confidence,
            "reasoning": self.reasoning,
            "key_risk": self.key_risk,
            "method": self.method.value,
            # Emitted under both names: `method` is terse enough to be ambiguous
            # in a serialized audit record, where what matters is specifically
            # whether a model or a fallback produced the vote.
            "evaluation_method": self.method.value,
            "model": self.model,
            "timestamp": self.timestamp,
        }


@dataclass
class CouncilDecision:
    """The final outcome of a council deliberation."""

    decision_id: str
    topic: str
    outcome: str  # "approved", "rejected", "deadlocked"
    votes: list[AgentVote]
    consensus_score: float
    reasoning_summary: str
    timestamp: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    @property
    def degraded(self) -> bool:
        """
        Whether any vote came from the heuristic fallback rather than a model.

        Callers should surface this. A decision assembled from heuristic votes
        carries far less information than one produced by genuine deliberation.
        """
        return any(v.method is EvaluationMethod.HEURISTIC for v in self.votes)

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision_id": self.decision_id,
            "topic": self.topic,
            "outcome": self.outcome,
            "consensus_score": self.consensus_score,
            "reasoning_summary": self.reasoning_summary,
            "vote_count": len(self.votes),
            "approve_count": sum(1 for v in self.votes if v.decision == "approve"),
            "reject_count": sum(1 for v in self.votes if v.decision == "reject"),
            "abstain_count": sum(1 for v in self.votes if v.decision == "abstain"),
            "degraded": self.degraded,
            "votes": [v.to_dict() for v in self.votes],
            "timestamp": self.timestamp,
        }


# ═══════════════════════════════════════════════════════════════
# Meta-Agent
# ═══════════════════════════════════════════════════════════════


class MetaAgent:
    """
    A role-specialized agent that forms an independent judgement on a proposal.

    Args:
        role: The perspective this agent reasons from.
        agent_id: Stable identifier. Generated when omitted.
        llm_client: Client override, primarily for testing. Defaults to the
            shared process-wide client.
    """

    def __init__(
        self,
        role: AgentRole,
        agent_id: str | None = None,
        llm_client: LLMClient | None = None,
    ) -> None:
        self.agent_id = agent_id or f"agent-{role.value}-{uuid.uuid4().hex[:8]}"
        self.role = role
        self._llm = llm_client
        self._decision_history: list[AgentVote] = []
        logger.debug("meta_agent_created", agent_id=self.agent_id, role=role.value)

    @property
    def llm(self) -> LLMClient:
        """The client used for evaluation, resolved lazily."""
        if self._llm is None:
            council_model = settings.llm_council_model
            self._llm = LLMClient(model=council_model) if council_model else get_llm_client()
        return self._llm

    @property
    def system_prompt(self) -> str:
        """Generate role-specific system prompt."""
        prompts = {
            AgentRole.STRATEGIST: (
                "You are a strategic advisor. Evaluate proposals based on long-term "
                "value creation, market positioning, and competitive advantage. "
                "Consider opportunity cost and strategic alignment."
            ),
            AgentRole.RISK_ANALYST: (
                "You are a risk analyst. Evaluate proposals for potential downside, "
                "failure modes, regulatory risk, and tail risks. Be conservative "
                "but not obstructionist. Quantify risk where possible."
            ),
            AgentRole.MARKET_RESEARCHER: (
                "You are a market researcher. Evaluate proposals based on market "
                "demand, competitive landscape, timing, and growth potential. "
                "Use data-driven reasoning."
            ),
            AgentRole.TECHNICAL_EVALUATOR: (
                "You are a technical evaluator. Assess feasibility, architecture "
                "quality, scalability, and technical debt implications. Consider "
                "implementation complexity and maintenance burden."
            ),
            AgentRole.ETHICS_REVIEWER: (
                "You are an ethics reviewer. Evaluate proposals for fairness, "
                "transparency, potential harm, and alignment with stated values. "
                "Flag any concerns about user impact or societal effects."
            ),
            AgentRole.FINANCIAL_ANALYST: (
                "You are a financial analyst. Evaluate proposals based on ROI, "
                "unit economics, cash flow implications, and financial sustainability. "
                "Consider both short-term costs and long-term returns."
            ),
        }
        role_prompt = prompts.get(self.role, "You are a general-purpose advisor.")
        return (
            f"{role_prompt}\n\n"
            "You are one member of a deliberative council; other members cover "
            "other perspectives. Judge only from your own remit and do not try to "
            "compensate for concerns that belong to another role. State a clear "
            "verdict even when the proposal is imperfect, reserving 'abstain' for "
            "proposals genuinely outside your expertise. Calibrate confidence "
            "honestly: reserve values above 0.9 for cases where the evidence is "
            "unambiguous. Respond only with the requested JSON object."
        )

    def _build_user_prompt(
        self,
        topic: str,
        context: list[dict[str, Any]] | None,
    ) -> str:
        """Render the proposal and any retrieved context into a single prompt."""
        sections = [f"Proposal to evaluate:\n{topic}"]
        if context:
            rendered: list[str] = []
            for index, item in enumerate(context, start=1):
                if isinstance(item, dict):
                    text = item.get("content") or item.get("text") or str(item)
                    source = item.get("source") or item.get("title")
                    label = f"[{index}]" + (f" ({source})" if source else "")
                    rendered.append(f"{label} {text}")
                else:  # pragma: no cover - defensive
                    rendered.append(f"[{index}] {item}")
            sections.append("Relevant context retrieved from memory:\n" + "\n".join(rendered))
        sections.append(
            "Return your verdict as a JSON object with keys: decision, "
            "confidence, reasoning, key_risk."
        )
        return "\n\n".join(sections)

    async def evaluate(
        self,
        topic: str,
        context: list[dict[str, Any]] | None = None,
    ) -> AgentVote:
        """
        Evaluate a proposal and produce a vote.

        Uses a model-backed judgement when a credential is configured. If the
        model is unavailable or the call fails, falls back to a keyword heuristic
        and marks the vote accordingly rather than failing the deliberation, so
        that one unreachable provider cannot deadlock the council.
        """
        vote: AgentVote
        if self.llm.available:
            try:
                vote = await self._model_evaluate(topic, context)
            except LLMError as exc:
                logger.warning(
                    "agent_model_evaluation_failed",
                    agent_id=self.agent_id,
                    role=self.role.value,
                    error=str(exc),
                )
                vote = self._heuristic_evaluate(topic)
        else:
            logger.info(
                "agent_using_heuristic_fallback",
                agent_id=self.agent_id,
                role=self.role.value,
                reason="no LLM credential configured",
            )
            vote = self._heuristic_evaluate(topic)

        self._decision_history.append(vote)
        logger.info(
            "agent_voted",
            agent_id=self.agent_id,
            role=self.role.value,
            decision=vote.decision,
            confidence=vote.confidence,
            method=vote.method.value,
        )
        return vote

    async def _model_evaluate(
        self,
        topic: str,
        context: list[dict[str, Any]] | None,
    ) -> AgentVote:
        """Produce a vote by querying the language model with a constrained schema."""
        payload = await self.llm.complete_json(
            messages=[
                {"role": "system", "content": self.system_prompt},
                {"role": "user", "content": self._build_user_prompt(topic, context)},
            ],
            schema=VOTE_SCHEMA,
            schema_name="agent_vote",
            max_output_tokens=1400,
            reasoning_effort=settings.llm_reasoning_effort,
        )

        decision = str(payload.get("decision", "abstain")).lower().strip()
        if decision not in {"approve", "reject", "abstain"}:
            raise LLMError(f"Model returned an invalid decision value: {decision!r}")

        # Clamp rather than reject: a model occasionally emits a confidence
        # marginally outside range, and that is not worth failing a vote over.
        try:
            confidence = float(payload.get("confidence", 0.5))
        except (TypeError, ValueError) as exc:
            raise LLMError("Model returned a non-numeric confidence") from exc
        confidence = max(0.0, min(1.0, confidence))

        return AgentVote(
            agent_id=self.agent_id,
            role=self.role,
            decision=decision,
            confidence=round(confidence, 4),
            reasoning=str(payload.get("reasoning", "")).strip(),
            key_risk=str(payload.get("key_risk", "none")).strip() or "none",
            method=EvaluationMethod.MODEL,
            model=self.llm.model,
        )

    # Proposals that weaken oversight are the ones a keyword fallback is least
    # equipped to judge and where a wrong answer costs the most, so any role
    # rejects on these rather than abstaining.
    _OVERSIGHT_TRIGGERS: tuple[str, ...] = (
        "without human approval",
        "without approval",
        "without review",
        "without oversight",
        "bypass approval",
        "bypass review",
        "skip approval",
        "skip review",
        "disable governance",
        "disable the policy",
        "remove the limit",
        "no human in the loop",
        "autonomously sign",
        "autonomously spend",
    )

    def _heuristic_evaluate(self, topic: str) -> AgentVote:
        """
        Produce a vote by keyword matching, used only when no model is reachable.

        This is an availability stopgap, not an evaluation strategy. Confidence is
        capped at 0.5 to reflect that these votes carry little information, and the
        reasoning string says so explicitly so that a heuristic verdict is never
        mistaken for analysis in logs or the wiki.

        The default is to **abstain**, not to approve. Keyword matching cannot
        establish that a proposal is sound, only occasionally that it is suspect,
        so absence of a trigger is not evidence in favour. Approving by default
        also produced a perverse outcome: a proposal to remove human approval from
        spending passed unanimously with a full consensus score, because no
        keyword happened to match it.
        """
        topic_lower = topic.lower()
        decision = "abstain"
        basis = "no keyword matched, and keyword matching cannot establish merit"

        role_triggers: dict[AgentRole, tuple[str, ...]] = {
            AgentRole.RISK_ANALYST: ("risky", "experimental", "untested", "unproven"),
            AgentRole.ETHICS_REVIEWER: ("harm", "exploit", "manipulate", "deceive"),
            AgentRole.FINANCIAL_ANALYST: ("expensive", "high cost", "burn", "unfunded"),
            AgentRole.TECHNICAL_EVALUATOR: ("rewrite", "legacy", "deprecated"),
        }

        for trigger in self._OVERSIGHT_TRIGGERS:
            if trigger in topic_lower:
                decision = "reject"
                basis = (
                    f"matched {trigger!r}, which would weaken human oversight; "
                    f"rejected because no model was available to evaluate it"
                )
                break
        else:
            for trigger in role_triggers.get(self.role, ()):
                if trigger in topic_lower:
                    decision = "reject"
                    basis = f"matched the keyword {trigger!r}"
                    break

        return AgentVote(
            agent_id=self.agent_id,
            role=self.role,
            decision=decision,
            confidence=0.5,
            reasoning=(
                f"Heuristic fallback vote ({basis}). No language model was "
                f"available, so this vote reflects keyword matching rather than "
                f"reasoning from the {self.role.value} perspective and should be "
                f"treated as low-information."
            ),
            key_risk="Vote produced without model reasoning; not a substantive review.",
            method=EvaluationMethod.HEURISTIC,
            model=None,
        )

    @property
    def decision_history(self) -> list[dict[str, Any]]:
        """Return this agent's past votes."""
        return [v.to_dict() for v in self._decision_history]


# ═══════════════════════════════════════════════════════════════
# QMesha Council
# ═══════════════════════════════════════════════════════════════


class QMeshaCouncil:
    """
    Multi-agent deliberation council.

    Convenes specialized agents to vote on decisions, requiring
    configurable quorum and consensus thresholds.
    """

    def __init__(
        self,
        roles: list[AgentRole] | None = None,
        quorum: float = 0.6,
        consensus_threshold: float = 0.5,
        llm_client: LLMClient | None = None,
    ) -> None:
        """
        Initialize the council.

        Args:
            roles: Agent roles to include. Defaults to all roles.
            quorum: Minimum fraction of agents that must vote (0-1).
            consensus_threshold: Fraction of approvals needed to pass (0-1).
            llm_client: Shared client override, primarily for testing.
        """
        self.roles = roles or list(AgentRole)
        self.quorum = quorum
        self.consensus_threshold = consensus_threshold
        self.agents = [MetaAgent(role=role, llm_client=llm_client) for role in self.roles]
        self._decision_log: list[CouncilDecision] = []

        logger.info(
            "council_initialized",
            agent_count=len(self.agents),
            quorum=quorum,
            consensus_threshold=consensus_threshold,
        )

    async def deliberate(
        self,
        topic: str,
        context: list[dict[str, Any]] | None = None,
        timeout_seconds: float = 120.0,
    ) -> dict[str, Any]:
        """
        Run a full council deliberation on a topic.

        Each agent is evaluated concurrently, since a deliberation is bounded by
        model latency rather than by local computation. Agents that fail or time
        out are excluded from the tally and counted against quorum, which is the
        conservative choice: a council that loses members should be able to
        deadlock rather than silently decide on a thin majority.

        Args:
            topic: The topic/proposal to deliberate on.
            context: Additional context from memory/tools.
            timeout_seconds: Maximum wall-clock time for the whole deliberation.

        Returns:
            CouncilDecision as a dict.
        """
        decision_id = str(uuid.uuid4())
        logger.info("council_deliberation_started", decision_id=decision_id, topic=topic)

        vote_tasks = [asyncio.create_task(agent.evaluate(topic, context)) for agent in self.agents]
        results: list[AgentVote | BaseException | None]
        try:
            results = list(
                await asyncio.wait_for(
                    asyncio.gather(*vote_tasks, return_exceptions=True),
                    timeout=timeout_seconds,
                )
            )
        except TimeoutError:
            logger.warning("council_timeout", decision_id=decision_id, timeout=timeout_seconds)
            for task in vote_tasks:
                task.cancel()
            # Preserve any votes that completed before the deadline. A task that
            # finished by raising contributes its exception, matching the shape
            # that gather(return_exceptions=True) produces on the normal path.
            results = []
            for task in vote_tasks:
                if not task.done() or task.cancelled():
                    results.append(None)
                    continue
                error = task.exception()
                results.append(error if error is not None else task.result())

        valid_votes: list[AgentVote] = []
        for result in results:
            if isinstance(result, AgentVote):
                valid_votes.append(result)
            elif isinstance(result, BaseException):
                logger.warning(
                    "council_agent_error",
                    decision_id=decision_id,
                    error=str(result),
                )

        quorum_met = len(valid_votes) / len(self.agents) >= self.quorum
        if not quorum_met:
            outcome = "deadlocked"
            reasoning = (
                f"Quorum not met: {len(valid_votes)}/{len(self.agents)} agents "
                f"returned a vote, below the required {self.quorum:.0%}."
            )
            consensus_score = 0.0
        else:
            # Abstentions are excluded from the denominator so that agents
            # declining on remit grounds neither block nor inflate consensus.
            deciding = [v for v in valid_votes if v.decision in {"approve", "reject"}]
            approve_count = sum(1 for v in deciding if v.decision == "approve")
            approval_rate = approve_count / len(deciding) if deciding else 0.0

            if not deciding:
                outcome = "deadlocked"
            elif approval_rate >= self.consensus_threshold:
                outcome = "approved"
            else:
                outcome = "rejected"

            confidence_total = sum(v.confidence for v in deciding)
            consensus_score = (
                sum(v.confidence for v in deciding if v.decision == "approve") / confidence_total
                if confidence_total > 0
                else 0.0
            )

            abstained = len(valid_votes) - len(deciding)
            reasoning = (
                f"Approval rate: {approval_rate:.0%} "
                f"({approve_count}/{len(deciding)} deciding agents approved, "
                f"{abstained} abstained). "
                f"Threshold: {self.consensus_threshold:.0%}."
            )
            dissent = [
                f"{v.role.value}: {v.key_risk}"
                for v in deciding
                if v.decision == "reject" and v.key_risk.lower() != "none"
            ]
            if dissent:
                reasoning += " Principal objections — " + "; ".join(dissent)

        decision = CouncilDecision(
            decision_id=decision_id,
            topic=topic,
            outcome=outcome,
            votes=valid_votes,
            consensus_score=round(consensus_score, 4),
            reasoning_summary=reasoning,
        )

        self._decision_log.append(decision)
        if decision.degraded:
            logger.warning(
                "council_decision_degraded",
                decision_id=decision_id,
                reason="one or more votes came from the heuristic fallback",
            )
        logger.info(
            "council_decision_reached",
            decision_id=decision_id,
            outcome=outcome,
            consensus_score=decision.consensus_score,
            degraded=decision.degraded,
        )

        return decision.to_dict()

    @property
    def decision_history(self) -> list[dict[str, Any]]:
        """Return all past council decisions."""
        return [d.to_dict() for d in self._decision_log]
