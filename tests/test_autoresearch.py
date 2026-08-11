"""
Tests for the benchmark harness and the AutoResearch loop.

The property that matters here is epistemic: the loop must not claim an
improvement it has not measured. These tests therefore concentrate on the
significance logic, on the refusal to run without benchmarks, and on the
distinction between an observational run (nothing was changed) and an
experimental one (a candidate was applied). A loop that reported gains from
unchanged code would be worse than useless, so that case is asserted explicitly.
"""

from __future__ import annotations

import asyncio

import pytest

from qmesha.self_opt.autoresearch_loop import (
    ExperimentResult,
    _aggregate,
    _noise_floor,
    run_autoresearch_loop,
)
from qmesha.self_opt.benchmarks import (
    Benchmark,
    BenchmarkResult,
    _parse_pytest_counts,
    latency_benchmark,
    normalized_score,
    run_benchmarks,
)

# ═══════════════════════════════════════════════════════════════
# Benchmarks
# ═══════════════════════════════════════════════════════════════


class TestBenchmarkResult:
    def test_stdev_requires_two_samples(self):
        assert BenchmarkResult("b", 1.0, "u", samples=[1.0]).stdev == 0.0

    def test_relative_noise_is_dispersion_over_score(self):
        result = BenchmarkResult("b", 10.0, "u", samples=[9.0, 10.0, 11.0])
        assert result.relative_noise == pytest.approx(result.stdev / 10.0)

    def test_relative_noise_is_zero_for_a_zero_score(self):
        """Avoids a division by zero when a benchmark legitimately measures zero."""
        assert BenchmarkResult("b", 0.0, "u", samples=[0.0, 0.0]).relative_noise == 0.0


class TestBenchmarkExecution:
    @pytest.mark.asyncio
    async def test_median_is_used_rather_than_mean(self):
        """One anomalous trial should not move the reported score."""
        values = iter([10.0, 10.0, 10.0, 10.0, 500.0])
        bench = Benchmark(name="spiky", run=lambda: next(values), trials=5, warmup=0)
        result = await bench.execute()
        assert result.score == 10.0

    @pytest.mark.asyncio
    async def test_warmup_samples_are_discarded(self):
        calls: list[int] = []

        def measure() -> float:
            calls.append(1)
            return float(len(calls))

        bench = Benchmark(name="warm", run=measure, trials=2, warmup=3)
        result = await bench.execute()
        assert len(calls) == 5
        assert result.samples == [4.0, 5.0]

    @pytest.mark.asyncio
    async def test_async_operations_are_supported(self):
        async def measure() -> float:
            await asyncio.sleep(0)
            return 7.0

        result = await Benchmark(name="async", run=measure, trials=2, warmup=0).execute()
        assert result.score == 7.0

    @pytest.mark.asyncio
    async def test_failure_is_recorded_not_raised(self):
        """
        A broken benchmark must not abort a research run, but it must be visibly
        failed so that it cannot be mistaken for a score of zero.
        """

        def boom() -> float:
            raise RuntimeError("instrument malfunction")

        result = await Benchmark(name="broken", run=boom, trials=1, warmup=0).execute()
        assert result.succeeded is False
        assert "instrument malfunction" in result.error
        assert result.score == 0.0

    @pytest.mark.asyncio
    async def test_latency_benchmark_is_lower_is_better(self):
        bench = latency_benchmark("sleepy", lambda: None, trials=2)
        result = await bench.execute()
        assert result.higher_is_better is False
        assert result.unit == "ms"

    @pytest.mark.asyncio
    async def test_benchmarks_run_sequentially_and_are_keyed_by_name(self):
        results = await run_benchmarks(
            [
                Benchmark(name="a", run=lambda: 1.0, trials=1, warmup=0),
                Benchmark(name="b", run=lambda: 2.0, trials=1, warmup=0),
            ]
        )
        assert set(results) == {"a", "b"}


class TestNormalization:
    def test_higher_is_better_passes_through(self):
        assert normalized_score(BenchmarkResult("b", 5.0, "u")) == 5.0

    def test_lower_is_better_is_inverted(self):
        """
        Inversion keeps the value positive so percentage change stays meaningful.
        """
        assert normalized_score(BenchmarkResult("b", 4.0, "ms", higher_is_better=False)) == 0.25

    def test_zero_latency_does_not_divide_by_zero(self):
        assert normalized_score(BenchmarkResult("b", 0.0, "ms", higher_is_better=False)) == 0.0


class TestPytestOutputParsing:
    def test_counts_passes_and_failures(self):
        assert _parse_pytest_counts("== 12 passed, 3 failed in 1.2s ==") == (12, 3)

    def test_errors_count_as_failures(self):
        assert _parse_pytest_counts("== 5 passed, 2 errors in 0.5s ==") == (5, 2)

    def test_all_passing(self):
        assert _parse_pytest_counts("== 66 passed in 110.98s ==") == (66, 0)

    def test_unrecognized_output_yields_zeroes(self):
        assert _parse_pytest_counts("internal error, no summary") == (0, 0)


# ═══════════════════════════════════════════════════════════════
# Aggregation
# ═══════════════════════════════════════════════════════════════


class TestAggregation:
    def test_failed_benchmark_contributes_zero(self):
        """
        A candidate must not raise its aggregate by breaking a measurement.

        Dropping failed terms from the average would reward exactly that.
        """
        results = {
            "good": BenchmarkResult("good", 1.0, "u", samples=[1.0]),
            "broken": BenchmarkResult("broken", 0.0, "u", succeeded=False),
        }
        assert _aggregate(results) == 0.5

    def test_empty_results_aggregate_to_zero(self):
        assert _aggregate({}) == 0.0

    def test_noise_floor_takes_the_worst_constituent(self):
        results = {
            "steady": BenchmarkResult("steady", 100.0, "u", samples=[100.0, 100.0]),
            "jittery": BenchmarkResult("jittery", 10.0, "u", samples=[8.0, 12.0]),
        }
        assert _noise_floor(results) == pytest.approx(results["jittery"].relative_noise)


# ═══════════════════════════════════════════════════════════════
# The loop
# ═══════════════════════════════════════════════════════════════


class TestResearchLoopGuards:
    @pytest.mark.asyncio
    async def test_refuses_to_run_without_benchmarks(self):
        """Optimization claims without measurement are not results."""
        with pytest.raises(ValueError, match="at least one benchmark"):
            await run_autoresearch_loop("make it faster", benchmarks=[])

    @pytest.mark.asyncio
    async def test_unusable_baseline_fails_the_run(self):
        """A run cannot proceed if the baseline itself could not be measured."""

        def broken() -> float:
            raise RuntimeError("no instrument")

        outcome = await run_autoresearch_loop(
            "improve throughput",
            benchmarks=[Benchmark(name="broken", run=broken, trials=1, warmup=0)],
            max_iterations=2,
        )
        assert outcome["status"] == "failed"
        assert outcome["iterations_count"] == 0


class TestObservationalMode:
    @pytest.mark.asyncio
    async def test_unchanged_system_yields_no_validated_hypotheses(self):
        """
        The central honesty property: re-measuring unchanged code must not be
        reported as an improvement, however the numbers happen to fall.
        """
        outcome = await run_autoresearch_loop(
            "reduce latency of the widget path",
            target_module="widget",
            benchmarks=[Benchmark(name="stable", run=lambda: 100.0, trials=3, warmup=0)],
            max_iterations=2,
        )
        assert outcome["validated_count"] == 0
        assert outcome["total_improvement"] == 0.0
        for iteration in outcome["iterations"]:
            assert iteration["details"]["change_applied"] is False

    @pytest.mark.asyncio
    async def test_noise_is_not_reported_as_significant(self):
        """A delta smaller than the measurement's own dispersion proves nothing."""
        samples = iter([100.0, 90.0, 110.0] * 20)
        outcome = await run_autoresearch_loop(
            "reduce latency",
            benchmarks=[Benchmark(name="noisy", run=lambda: next(samples), trials=3, warmup=0)],
            max_iterations=1,
        )
        iteration = outcome["iterations"][0]
        assert iteration["noise_floor"] > 0
        assert iteration["is_improvement"] is False


class TestExperimentalMode:
    @pytest.mark.asyncio
    async def test_genuine_improvement_is_detected_and_validated(self):
        """A real, large effect must be recognised."""
        baseline = Benchmark(name="latency", run=lambda: 100.0, trials=3, warmup=0)

        async def apply_candidate(hypothesis, benchmarks):
            return {
                "latency": BenchmarkResult("latency", 200.0, "u", samples=[200.0, 200.0, 200.0])
            }

        outcome = await run_autoresearch_loop(
            "double the throughput",
            benchmarks=[baseline],
            max_iterations=1,
            candidate_runner=apply_candidate,
        )
        assert outcome["validated_count"] == 1
        iteration = outcome["iterations"][0]
        assert iteration["improvement_pct"] == pytest.approx(1.0)
        assert iteration["is_improvement"] is True
        assert iteration["details"]["change_applied"] is True

    @pytest.mark.asyncio
    async def test_regression_is_not_accepted(self):
        async def worse(hypothesis, benchmarks):
            return {"latency": BenchmarkResult("latency", 50.0, "u", samples=[50.0, 50.0, 50.0])}

        outcome = await run_autoresearch_loop(
            "attempt an optimisation",
            benchmarks=[Benchmark(name="latency", run=lambda: 100.0, trials=3, warmup=0)],
            max_iterations=1,
            candidate_runner=worse,
        )
        assert outcome["validated_count"] == 0
        assert outcome["iterations"][0]["improvement"] < 0

    @pytest.mark.asyncio
    async def test_improvement_below_threshold_is_rejected(self):
        """A statistically real but trivial gain should not be accepted."""

        async def marginal(hypothesis, benchmarks):
            return {
                "latency": BenchmarkResult("latency", 101.0, "u", samples=[101.0, 101.0, 101.0])
            }

        outcome = await run_autoresearch_loop(
            "shave a little latency",
            benchmarks=[Benchmark(name="latency", run=lambda: 100.0, trials=3, warmup=0)],
            max_iterations=1,
            improvement_threshold=0.25,
            candidate_runner=marginal,
        )
        assert outcome["validated_count"] == 0

    @pytest.mark.asyncio
    async def test_convergence_stops_the_loop_early(self):
        """
        Three consecutive null results should end the run rather than burning
        the remaining budget on further model calls.
        """
        outcome = await run_autoresearch_loop(
            "keep trying",
            benchmarks=[Benchmark(name="flat", run=lambda: 10.0, trials=2, warmup=0)],
            max_iterations=10,
        )
        assert outcome["status"] == "converged"
        assert outcome["iterations_count"] == 3


class TestHypothesisGeneration:
    @pytest.mark.asyncio
    async def test_model_hypotheses_are_used_when_available(self, monkeypatch, fake_llm):
        client = fake_llm(
            json_response={
                "statement": "Cache the compiled regex at module import",
                "rationale": "Recompilation dominates the hot path",
                "expected_improvement": 0.2,
                "confidence": 0.7,
                "measurement_plan": "Compare median latency over five trials",
            }
        )
        monkeypatch.setattr("qmesha.self_opt.autoresearch_loop.get_llm_client", lambda: client)
        outcome = await run_autoresearch_loop(
            "reduce regex overhead",
            benchmarks=[Benchmark(name="flat", run=lambda: 10.0, trials=2, warmup=0)],
            max_iterations=1,
        )
        hypothesis = outcome["hypotheses"][0]
        assert hypothesis["generated_by"] == "llm"
        assert hypothesis["statement"] == "Cache the compiled regex at module import"
        assert hypothesis["confidence"] == 0.7

    @pytest.mark.asyncio
    async def test_measurements_and_history_are_given_to_the_model(self, monkeypatch, fake_llm):
        """
        Without prior outcomes in the prompt the model repeats rejected ideas.
        """
        client = fake_llm(
            json_response={
                "statement": "Some change",
                "rationale": "r",
                "expected_improvement": 0.1,
                "confidence": 0.5,
                "measurement_plan": "m",
            }
        )
        monkeypatch.setattr("qmesha.self_opt.autoresearch_loop.get_llm_client", lambda: client)
        await run_autoresearch_loop(
            "improve the parser",
            target_module="parser",
            benchmarks=[Benchmark(name="parse_rate", run=lambda: 42.0, trials=2, warmup=0)],
            max_iterations=2,
        )
        first_prompt = client.calls[0]["messages"][1]["content"]
        second_prompt = client.calls[1]["messages"][1]["content"]

        assert "parse_rate" in first_prompt
        assert "improve the parser" in first_prompt
        assert "None yet" in first_prompt
        assert "Some change" in second_prompt  # prior attempt carried forward

    @pytest.mark.asyncio
    async def test_fallback_hypothesis_is_labelled(self, monkeypatch, fake_llm):
        monkeypatch.setattr(
            "qmesha.self_opt.autoresearch_loop.get_llm_client",
            lambda: fake_llm(available=False),
        )
        outcome = await run_autoresearch_loop(
            "improve something",
            benchmarks=[Benchmark(name="flat", run=lambda: 10.0, trials=2, warmup=0)],
            max_iterations=1,
        )
        hypothesis = outcome["hypotheses"][0]
        assert hypothesis["generated_by"] == "fallback"
        assert hypothesis["confidence"] <= 0.25
        assert "not a hypothesis derived from" in hypothesis["rationale"]

    @pytest.mark.asyncio
    async def test_model_failure_falls_back_rather_than_aborting(self, monkeypatch, fake_llm):
        from qmesha.llm import LLMError

        monkeypatch.setattr(
            "qmesha.self_opt.autoresearch_loop.get_llm_client",
            lambda: fake_llm(raise_error=LLMError("provider down")),
        )
        outcome = await run_autoresearch_loop(
            "improve something",
            benchmarks=[Benchmark(name="flat", run=lambda: 10.0, trials=2, warmup=0)],
            max_iterations=1,
        )
        assert outcome["hypotheses"][0]["generated_by"] == "fallback"


class TestExperimentResultModel:
    def test_insignificant_positive_delta_is_not_an_improvement(self):
        result = ExperimentResult(improvement=0.5, improvement_pct=0.01, significant=False)
        assert result.is_improvement is False

    def test_significant_positive_delta_is_an_improvement(self):
        result = ExperimentResult(improvement=0.5, improvement_pct=0.30, significant=True)
        assert result.is_improvement is True

    def test_significant_negative_delta_is_not_an_improvement(self):
        result = ExperimentResult(improvement=-0.5, improvement_pct=-0.30, significant=True)
        assert result.is_improvement is False


@pytest.mark.integration
class TestAutoResearchLive:
    @pytest.mark.asyncio
    async def test_live_model_proposes_a_specific_hypothesis(self, live_llm, monkeypatch):
        """A real model should name a mechanism, not restate the directive."""
        monkeypatch.setattr("qmesha.self_opt.autoresearch_loop.get_llm_client", lambda: live_llm)

        def slow_fib() -> float:
            def fib(n: int) -> int:
                return n if n < 2 else fib(n - 1) + fib(n - 2)

            import time

            start = time.perf_counter()
            fib(18)
            return (time.perf_counter() - start) * 1000

        outcome = await run_autoresearch_loop(
            "Reduce the latency of the naive recursive Fibonacci implementation",
            target_module="compute",
            benchmarks=[
                Benchmark(
                    name="fib_latency",
                    run=slow_fib,
                    unit="ms",
                    higher_is_better=False,
                    trials=3,
                    warmup=1,
                )
            ],
            max_iterations=1,
        )
        hypothesis = outcome["hypotheses"][0]
        assert hypothesis["generated_by"] == "llm"
        assert len(hypothesis["statement"]) > 30
        # Memoization or an iterative rewrite are the obvious answers; a useful
        # hypothesis should mention one of the standard mechanisms.
        assert any(
            term in hypothesis["statement"].lower()
            for term in ("memo", "cache", "iterative", "dynamic", "bottom-up", "doubling")
        )
