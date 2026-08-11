"""
AutoResearch Loop — Measurement-driven optimization research.

Runs a hypothesis to experiment to evaluation cycle against a target that is
actually measured. A language model proposes concrete, testable optimization
hypotheses; each hypothesis is evaluated by executing real benchmarks; and
findings that survive a significance check are written to the wiki as
recommendations.

Scope, stated deliberately: this loop **researches** improvements, it does not
apply them to QMesha's own source. Nothing here edits or commits code. An agent
that rewrites itself and then judges the result using benchmarks it also
controls has no meaningful check on its behaviour, so the commit boundary is
left to a human. What the loop automates is the expensive part — proposing
candidate changes and measuring them honestly — and what it hands back is
evidence.

Two properties make the evidence trustworthy:

* **Baselines are measured, not assumed.** Every run establishes its own
  baseline by executing the benchmarks in the current environment, because a
  score recorded on different hardware is not a valid comparison.
* **Improvements must clear observed noise.** A candidate is accepted only if
  its gain exceeds both the configured threshold and the measurement's own
  dispersion, which prevents the loop from ratifying random fluctuation.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import structlog

from qmesha.config import settings
from qmesha.llm import LLMError, get_llm_client
from qmesha.self_opt.benchmarks import (
    Benchmark,
    BenchmarkResult,
    normalized_score,
    run_benchmarks,
)

logger = structlog.get_logger(__name__)


HYPOTHESIS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "statement": {
            "type": "string",
            "description": (
                "A specific, testable optimization hypothesis naming the "
                "mechanism of improvement. Not a vague aspiration."
            ),
        },
        "rationale": {
            "type": "string",
            "description": "Why this change would plausibly improve the metric.",
        },
        "expected_improvement": {
            "type": "number",
            "description": "Expected fractional improvement, e.g. 0.10 for 10%.",
        },
        "confidence": {
            "type": "number",
            "description": "Confidence that the hypothesis holds, 0.0 to 1.0.",
        },
        "measurement_plan": {
            "type": "string",
            "description": "How the effect would be observed in the benchmark.",
        },
    },
    "required": [
        "statement",
        "rationale",
        "expected_improvement",
        "confidence",
        "measurement_plan",
    ],
}


# ═══════════════════════════════════════════════════════════════
# Models
# ═══════════════════════════════════════════════════════════════


@dataclass
class Hypothesis:
    """A research hypothesis to test."""

    hypothesis_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    statement: str = ""
    target_module: str = ""
    expected_improvement: float = 0.0
    confidence: float = 0.5
    status: str = "proposed"  # proposed, testing, validated, rejected
    rationale: str = ""
    measurement_plan: str = ""
    generated_by: str = "llm"  # llm | fallback

    def to_dict(self) -> dict[str, Any]:
        return {
            "hypothesis_id": self.hypothesis_id,
            "statement": self.statement,
            "target_module": self.target_module,
            "expected_improvement": self.expected_improvement,
            "confidence": self.confidence,
            "status": self.status,
            "rationale": self.rationale,
            "measurement_plan": self.measurement_plan,
            "generated_by": self.generated_by,
        }


@dataclass
class ExperimentResult:
    """Result of a single experiment iteration."""

    experiment_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    hypothesis_id: str = ""
    baseline_score: float = 0.0
    experiment_score: float = 0.0
    improvement: float = 0.0
    improvement_pct: float = 0.0
    significant: bool = False
    noise_floor: float = 0.0
    benchmark_results: dict[str, Any] = field(default_factory=dict)
    details: dict[str, Any] = field(default_factory=dict)
    timestamp: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    @property
    def is_improvement(self) -> bool:
        """
        Whether this experiment improved on the baseline.

        Requires statistical significance in addition to a positive delta, so a
        gain indistinguishable from measurement noise is not counted.
        """
        return self.improvement > 0 and self.significant

    def to_dict(self) -> dict[str, Any]:
        return {
            "experiment_id": self.experiment_id,
            "hypothesis_id": self.hypothesis_id,
            "baseline_score": round(self.baseline_score, 6),
            "experiment_score": round(self.experiment_score, 6),
            "improvement": round(self.improvement, 6),
            "improvement_pct": round(self.improvement_pct, 6),
            "significant": self.significant,
            "noise_floor": round(self.noise_floor, 6),
            "is_improvement": self.is_improvement,
            "benchmark_results": self.benchmark_results,
            "details": self.details,
            "timestamp": self.timestamp,
        }


@dataclass
class ResearchRun:
    """A complete AutoResearch run with multiple iterations."""

    run_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    directive: str = ""
    target_module: str = ""
    iterations: list[ExperimentResult] = field(default_factory=list)
    hypotheses: list[Hypothesis] = field(default_factory=list)
    baseline_score: float = 0.0
    best_score: float = 0.0
    total_improvement: float = 0.0
    status: str = "running"  # running, converged, max_iterations, failed
    started_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    completed_at: str | None = None

    @property
    def validated_hypotheses(self) -> list[Hypothesis]:
        """Hypotheses whose experiments showed a significant improvement."""
        return [h for h in self.hypotheses if h.status == "validated"]

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "directive": self.directive,
            "target_module": self.target_module,
            "iterations_count": len(self.iterations),
            "baseline_score": round(self.baseline_score, 6),
            "best_score": round(self.best_score, 6),
            "total_improvement": round(self.total_improvement, 6),
            "validated_count": len(self.validated_hypotheses),
            "status": self.status,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "iterations": [r.to_dict() for r in self.iterations],
            "hypotheses": [h.to_dict() for h in self.hypotheses],
        }


# ═══════════════════════════════════════════════════════════════
# Core AutoResearch Engine
# ═══════════════════════════════════════════════════════════════


async def run_autoresearch_loop(
    research_directive: str,
    target_module: str = "main",
    benchmarks: list[Benchmark] | None = None,
    max_iterations: int | None = None,
    improvement_threshold: float | None = None,
    candidate_runner: Any = None,
) -> dict[str, Any]:
    """
    Execute a measurement-driven optimization research loop.

    Args:
        research_directive: What to investigate, in natural language.
        target_module: Which component the directive concerns.
        benchmarks: Benchmarks defining the metric. Required; without a
            measurable target the loop cannot produce evidence and will refuse
            to run rather than fabricate a score.
        max_iterations: Maximum hypotheses to test.
        improvement_threshold: Minimum fractional gain to accept.
        candidate_runner: Optional async callable
            ``(hypothesis, benchmarks) -> dict[str, BenchmarkResult]`` that
            applies a candidate change and re-measures. When omitted, the loop
            performs an *observational* run: it re-measures the unchanged system
            for each hypothesis, which quantifies real measurement noise and
            correctly concludes that no hypothesis has been demonstrated. This
            default is what makes the loop honest out of the box, since the
            alternative would be inventing an effect that was never applied.

    Returns:
        Research run results as a dict.

    Raises:
        ValueError: If no benchmarks are supplied.
    """
    if not benchmarks:
        raise ValueError(
            "AutoResearch requires at least one benchmark. Optimization claims "
            "without measurement are not results; see qmesha.self_opt.benchmarks."
        )

    max_iter = max_iterations or settings.autoresearch_max_iterations
    threshold = (
        improvement_threshold
        if improvement_threshold is not None
        else settings.autoresearch_improvement_threshold
    )

    run = ResearchRun(directive=research_directive, target_module=target_module)
    logger.info(
        "autoresearch_started",
        run_id=run.run_id,
        directive=research_directive[:100],
        target=target_module,
        max_iterations=max_iter,
        benchmarks=[b.name for b in benchmarks],
        mode="experimental" if candidate_runner else "observational",
    )

    # Step 1: Measure the baseline in this environment.
    baseline_results = await run_benchmarks(benchmarks)
    baseline_score = _aggregate(baseline_results)
    noise_floor = _noise_floor(baseline_results)
    run.baseline_score = baseline_score
    run.best_score = baseline_score

    if baseline_score <= 0:
        run.status = "failed"
        run.completed_at = datetime.now(UTC).isoformat()
        logger.error(
            "autoresearch_baseline_failed",
            run_id=run.run_id,
            detail="benchmarks produced no usable baseline",
        )
        return run.to_dict()

    logger.info(
        "autoresearch_baseline_measured",
        run_id=run.run_id,
        baseline_score=round(baseline_score, 6),
        noise_floor=round(noise_floor, 6),
    )

    current_score = baseline_score
    consecutive_no_improvement = 0
    max_no_improvement = 3

    for iteration in range(max_iter):
        hypothesis = await _generate_hypothesis(
            directive=research_directive,
            target_module=target_module,
            current_score=current_score,
            baseline_results=baseline_results,
            previous_results=run.iterations,
            previous_hypotheses=run.hypotheses,
        )
        run.hypotheses.append(hypothesis)
        logger.info(
            "autoresearch_hypothesis",
            run_id=run.run_id,
            iteration=iteration + 1,
            statement=hypothesis.statement[:120],
            generated_by=hypothesis.generated_by,
        )

        result = await _run_experiment(
            hypothesis=hypothesis,
            benchmarks=benchmarks,
            baseline_score=current_score,
            noise_floor=noise_floor,
            threshold=threshold,
            candidate_runner=candidate_runner,
        )
        run.iterations.append(result)

        if result.is_improvement and result.improvement_pct >= threshold:
            hypothesis.status = "validated"
            current_score = result.experiment_score
            run.best_score = max(run.best_score, current_score)
            run.total_improvement += result.improvement
            consecutive_no_improvement = 0
            await _log_to_wiki(result, hypothesis, target_module)
            logger.info(
                "autoresearch_improvement_found",
                run_id=run.run_id,
                improvement_pct=f"{result.improvement_pct:.2%}",
                new_score=round(current_score, 6),
            )
        else:
            hypothesis.status = "rejected"
            consecutive_no_improvement += 1
            logger.info(
                "autoresearch_no_improvement",
                run_id=run.run_id,
                iteration=iteration + 1,
                delta_pct=f"{result.improvement_pct:.2%}",
                significant=result.significant,
            )

        if consecutive_no_improvement >= max_no_improvement:
            run.status = "converged"
            logger.info(
                "autoresearch_converged",
                run_id=run.run_id,
                iterations=iteration + 1,
            )
            break
    else:
        run.status = "max_iterations"

    run.completed_at = datetime.now(UTC).isoformat()
    await _log_run_summary(run)

    logger.info(
        "autoresearch_completed",
        run_id=run.run_id,
        status=run.status,
        validated=len(run.validated_hypotheses),
        total_improvement=round(run.total_improvement, 6),
        best_score=round(run.best_score, 6),
    )
    return run.to_dict()


# ═══════════════════════════════════════════════════════════════
# Internal Functions
# ═══════════════════════════════════════════════════════════════


def _aggregate(results: dict[str, BenchmarkResult]) -> float:
    """
    Combine benchmark results into one comparable figure.

    Successful benchmarks are averaged after normalizing direction. A failed
    benchmark contributes zero rather than being skipped, so a candidate that
    breaks a measurement cannot improve its aggregate by silently removing a
    term from the average.
    """
    if not results:
        return 0.0
    return sum(normalized_score(r) if r.succeeded else 0.0 for r in results.values()) / len(results)


def _noise_floor(results: dict[str, BenchmarkResult]) -> float:
    """
    Estimate the relative noise of the aggregate metric.

    Takes the largest relative dispersion among constituent benchmarks: the
    aggregate is no more stable than its shakiest term.
    """
    if not results:
        return 0.0
    return max((r.relative_noise for r in results.values()), default=0.0)


async def _generate_hypothesis(
    directive: str,
    target_module: str,
    current_score: float,
    baseline_results: dict[str, BenchmarkResult],
    previous_results: list[ExperimentResult],
    previous_hypotheses: list[Hypothesis],
) -> Hypothesis:
    """
    Ask a model for the next hypothesis to test.

    Prior attempts and their measured outcomes are included in the prompt so
    that the model proposes something new rather than restating a rejected idea,
    which is the main failure mode of naive iterative prompting.
    """
    client = get_llm_client()
    if not client.available:
        return _fallback_hypothesis(target_module, previous_hypotheses)

    measured = "\n".join(
        f"- {r.name}: {r.score:.4f} {r.unit} (±{r.stdev:.4f} over {len(r.samples)} trials)"
        for r in baseline_results.values()
    )
    history = (
        "\n".join(
            f"- Tried: {h.statement}\n  Outcome: {_describe_outcome(h, previous_results)}"
            for h in previous_hypotheses
        )
        or "- None yet; this is the first hypothesis."
    )

    try:
        payload = await client.complete_json(
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are a performance engineer proposing optimization "
                        "hypotheses that will be tested empirically. Propose one "
                        "hypothesis at a time. It must be specific enough to "
                        "implement and measure: name the mechanism and the "
                        "expected direction of effect. Do not propose changes "
                        "that would weaken correctness guarantees or remove "
                        "safety checks to gain speed. Do not repeat a hypothesis "
                        "that has already been rejected; propose a materially "
                        "different mechanism instead. Be honest in your "
                        "confidence: most optimization hypotheses fail."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"Research directive: {directive}\n"
                        f"Target component: {target_module}\n\n"
                        f"Current measured performance:\n{measured}\n\n"
                        f"Aggregate score: {current_score:.4f}\n\n"
                        f"Previously tested hypotheses:\n{history}\n\n"
                        "Propose the next hypothesis to test as JSON."
                    ),
                },
            ],
            schema=HYPOTHESIS_SCHEMA,
            schema_name="hypothesis",
            max_output_tokens=1600,
            reasoning_effort=settings.llm_reasoning_effort,
        )
    except LLMError as exc:
        logger.warning("hypothesis_generation_failed", error=str(exc))
        return _fallback_hypothesis(target_module, previous_hypotheses)

    return Hypothesis(
        statement=str(payload.get("statement", "")).strip(),
        target_module=target_module,
        expected_improvement=max(0.0, float(payload.get("expected_improvement", 0.0))),
        confidence=max(0.0, min(1.0, float(payload.get("confidence", 0.5)))),
        status="testing",
        rationale=str(payload.get("rationale", "")).strip(),
        measurement_plan=str(payload.get("measurement_plan", "")).strip(),
        generated_by="llm",
    )


def _describe_outcome(hypothesis: Hypothesis, results: list[ExperimentResult]) -> str:
    """Summarize what happened to a hypothesis, for inclusion in the next prompt."""
    for result in results:
        if result.hypothesis_id == hypothesis.hypothesis_id:
            verdict = "improved significantly" if result.is_improvement else "no significant change"
            return f"{verdict} ({result.improvement_pct:+.2%})"
    return "not yet measured"


def _fallback_hypothesis(target_module: str, previous: list[Hypothesis]) -> Hypothesis:
    """
    Produce a placeholder hypothesis when no model is reachable.

    Labelled ``generated_by="fallback"`` and given low confidence so that
    downstream reporting can distinguish a genuine proposal from a template. The
    loop still measures honestly in this mode; only the idea is uninspired.
    """
    templates = [
        f"Reduce redundant work in {target_module} by memoizing repeated computations",
        f"Lower {target_module} latency by batching independent I/O operations",
        f"Improve {target_module} throughput by avoiding per-call object construction",
        f"Cut {target_module} overhead by deferring optional work until needed",
    ]
    statement = templates[len(previous) % len(templates)]
    return Hypothesis(
        statement=statement,
        target_module=target_module,
        expected_improvement=0.05,
        confidence=0.25,
        status="testing",
        rationale=(
            "Generated without model access. This is a generic template, not a "
            "hypothesis derived from the observed measurements."
        ),
        measurement_plan="Re-run the configured benchmarks and compare medians.",
        generated_by="fallback",
    )


async def _run_experiment(
    hypothesis: Hypothesis,
    benchmarks: list[Benchmark],
    baseline_score: float,
    noise_floor: float,
    threshold: float,
    candidate_runner: Any = None,
) -> ExperimentResult:
    """
    Measure a hypothesis and decide whether the result is credible.

    With a ``candidate_runner`` the change is applied and re-measured. Without
    one the system is simply re-measured unchanged, which yields a delta
    attributable to noise alone; treating that as a null result is the correct
    inference, and the ``details`` field records that no change was applied so
    the distinction survives into the report.
    """
    if candidate_runner is not None:
        results = await candidate_runner(hypothesis, benchmarks)
        mode = "experimental"
    else:
        results = await run_benchmarks(benchmarks)
        mode = "observational"

    experiment_score = _aggregate(results)
    improvement = experiment_score - baseline_score
    improvement_pct = improvement / baseline_score if baseline_score else 0.0

    # An effect must exceed both the acceptance threshold and the measurement's
    # own dispersion. Without the second condition the loop would ratify noise
    # whenever the benchmark happened to be noisier than the threshold.
    significance_floor = max(noise_floor, _noise_floor(results))
    significant = abs(improvement_pct) > significance_floor

    return ExperimentResult(
        hypothesis_id=hypothesis.hypothesis_id,
        baseline_score=baseline_score,
        experiment_score=experiment_score,
        improvement=improvement,
        improvement_pct=improvement_pct,
        significant=significant,
        noise_floor=significance_floor,
        benchmark_results={name: r.to_dict() for name, r in results.items()},
        details={
            "hypothesis": hypothesis.statement,
            "target": hypothesis.target_module,
            "confidence": hypothesis.confidence,
            "mode": mode,
            "change_applied": candidate_runner is not None,
            "threshold": threshold,
        },
    )


async def _log_to_wiki(
    result: ExperimentResult,
    hypothesis: Hypothesis,
    target_module: str,
) -> None:
    """Record a validated finding in the wiki as a recommendation for a human."""
    from qmesha.tools.obsidian_wiki_tools import create_wiki_page, update_wiki_section

    benchmark_lines = "\n".join(
        f"- `{name}`: {data['score']} {data['unit']} (±{data['stdev']}, {data['trials']} trials)"
        for name, data in result.benchmark_results.items()
    )

    try:
        await create_wiki_page(
            title=f"AutoResearch_{target_module}_{result.experiment_id[:8]}",
            content=(
                f"# AutoResearch Finding\n\n"
                f"**Hypothesis:** {hypothesis.statement}\n\n"
                f"**Rationale:** {hypothesis.rationale}\n\n"
                f"**Measurement plan:** {hypothesis.measurement_plan}\n\n"
                f"**Target module:** {target_module}\n\n"
                f"## Measured outcome\n\n"
                f"| Metric | Value |\n|---|---|\n"
                f"| Baseline (aggregate) | {result.baseline_score:.6f} |\n"
                f"| Experiment (aggregate) | {result.experiment_score:.6f} |\n"
                f"| Change | {result.improvement_pct:+.2%} |\n"
                f"| Noise floor | {result.noise_floor:.2%} |\n"
                f"| Statistically significant | {result.significant} |\n"
                f"| Change applied | {result.details.get('change_applied')} |\n\n"
                f"### Per-benchmark results\n\n{benchmark_lines}\n\n"
                f"**Proposed by:** {hypothesis.generated_by}  \n"
                f"**Model confidence:** {hypothesis.confidence:.2f}  \n"
                f"**Recorded:** {result.timestamp}\n\n"
                f"> This is a research finding, not an applied change. "
                f"Review before implementing.\n"
            ),
            folder="Experiments",
            tags=["autoresearch", target_module, "finding"],
            links=["Self_Improvement_Log", f"Module_{target_module}"],
        )

        await update_wiki_section(
            title="Self_Improvement_Log",
            section_heading="Latest Run",
            content=(
                f"- **{result.timestamp}**: {hypothesis.statement} → "
                f"{result.improvement_pct:+.2%} "
                f"(aggregate {result.experiment_score:.4f})"
            ),
            folder="Self_Improvement",
        )
    except Exception as exc:  # noqa: BLE001 - wiki is auxiliary, never fatal
        logger.warning("wiki_log_failed", error=str(exc))


async def _log_run_summary(run: ResearchRun) -> None:
    """Log the complete run summary to the wiki."""
    from qmesha.tools.obsidian_wiki_tools import create_wiki_page

    validated = run.validated_hypotheses
    findings = (
        "\n".join(f"- {h.statement} (confidence {h.confidence:.2f})" for h in validated)
        or "- No hypothesis produced a statistically significant improvement."
    )

    try:
        await create_wiki_page(
            title=f"ResearchRun_{run.run_id[:8]}",
            content=(
                f"# AutoResearch Run Summary\n\n"
                f"**Directive:** {run.directive}\n\n"
                f"**Target:** {run.target_module}\n\n"
                f"**Status:** {run.status}\n\n"
                f"| Metric | Value |\n|---|---|\n"
                f"| Hypotheses tested | {len(run.iterations)} |\n"
                f"| Validated | {len(validated)} |\n"
                f"| Measured baseline | {run.baseline_score:.6f} |\n"
                f"| Best score | {run.best_score:.6f} |\n"
                f"| Total improvement | {run.total_improvement:.6f} |\n\n"
                f"## Validated findings\n\n{findings}\n\n"
                f"**Duration:** {run.started_at} → {run.completed_at}\n"
            ),
            folder="Self_Improvement",
            tags=["autoresearch", "run_summary", run.target_module],
        )
    except Exception as exc:  # noqa: BLE001 - wiki is auxiliary, never fatal
        logger.warning("run_summary_log_failed", error=str(exc))
