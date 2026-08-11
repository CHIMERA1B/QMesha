"""
Benchmark harness for AutoResearch.

Provides the measurement substrate the optimization loop needs: a benchmark is
any named, repeatable procedure that returns a numeric score where higher is
better. Scores from separate benchmarks are not comparable to one another, only
to earlier runs of the same benchmark.

Measurement discipline matters more here than breadth of metrics. A loop that
accepts a change because a single noisy sample looked better will happily
accumulate regressions, so every benchmark is run for several trials and
summarized with dispersion alongside the central value. The loop compares
medians and requires the improvement to exceed observed noise before believing
it.
"""

from __future__ import annotations

import statistics
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import structlog

logger = structlog.get_logger(__name__)


@dataclass
class BenchmarkResult:
    """
    The outcome of running one benchmark for a number of trials.

    ``score`` is the median across trials rather than the mean, because a single
    slow trial caused by unrelated system activity should not move the figure the
    loop reasons about.
    """

    name: str
    score: float
    unit: str
    samples: list[float] = field(default_factory=list)
    higher_is_better: bool = True
    succeeded: bool = True
    error: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def stdev(self) -> float:
        """Standard deviation across trials; zero when fewer than two samples."""
        return statistics.stdev(self.samples) if len(self.samples) > 1 else 0.0

    @property
    def relative_noise(self) -> float:
        """
        Dispersion as a fraction of the score.

        Used as the significance floor: an improvement smaller than the
        measurement's own noise is not evidence of anything.
        """
        return self.stdev / abs(self.score) if self.score else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "score": round(self.score, 6),
            "unit": self.unit,
            "trials": len(self.samples),
            "stdev": round(self.stdev, 6),
            "relative_noise": round(self.relative_noise, 6),
            "higher_is_better": self.higher_is_better,
            "succeeded": self.succeeded,
            "error": self.error,
            "metadata": self.metadata,
        }


@dataclass
class Benchmark:
    """
    A named, repeatable measurement.

    Args:
        name: Stable identifier, used to compare against prior runs.
        run: Callable returning one numeric sample. May be sync or async.
        unit: Human-readable unit, for reporting only.
        higher_is_better: Whether larger samples represent better performance.
            Latency benchmarks set this to ``False``; the loop normalizes
            direction so that all comparisons are "higher is better".
        trials: Number of samples per evaluation.
        warmup: Samples discarded before recording, to avoid attributing
            first-call costs such as imports and JIT warmup to the change
            under test.
    """

    name: str
    run: Callable[[], Any]
    unit: str = "score"
    higher_is_better: bool = True
    trials: int = 5
    warmup: int = 1
    metadata: dict[str, Any] = field(default_factory=dict)

    async def _one_sample(self) -> float:
        outcome = self.run()
        if isinstance(outcome, Awaitable):
            outcome = await outcome
        return float(outcome)

    async def execute(self) -> BenchmarkResult:
        """Run warmup plus trials and summarize."""
        try:
            for _ in range(self.warmup):
                await self._one_sample()
            samples = [await self._one_sample() for _ in range(self.trials)]
        except Exception as exc:  # noqa: BLE001 - benchmark bodies are arbitrary
            logger.warning("benchmark_failed", benchmark=self.name, error=str(exc))
            return BenchmarkResult(
                name=self.name,
                score=0.0,
                unit=self.unit,
                higher_is_better=self.higher_is_better,
                succeeded=False,
                error=str(exc),
                metadata=self.metadata,
            )

        return BenchmarkResult(
            name=self.name,
            score=statistics.median(samples),
            unit=self.unit,
            samples=samples,
            higher_is_better=self.higher_is_better,
            metadata=self.metadata,
        )


# ═══════════════════════════════════════════════════════════════
# Built-in benchmarks
# ═══════════════════════════════════════════════════════════════


def latency_benchmark(
    name: str,
    operation: Callable[[], Any],
    trials: int = 5,
) -> Benchmark:
    """
    Wrap an operation as a wall-clock latency benchmark, measured in milliseconds.

    Lower is better, and the loop inverts the comparison accordingly.
    """

    async def timed() -> float:
        start = time.perf_counter()
        outcome = operation()
        if isinstance(outcome, Awaitable):
            await outcome
        return (time.perf_counter() - start) * 1000.0

    return Benchmark(
        name=name,
        run=timed,
        unit="ms",
        higher_is_better=False,
        trials=trials,
    )


def pytest_suite_benchmark(
    project_root: Path | str = ".",
    pytest_args: list[str] | None = None,
    timeout_seconds: float = 600.0,
) -> Benchmark:
    """
    Measure the fraction of the project's own test suite that passes.

    This is the benchmark that gives the loop a safety property rather than only
    a performance one: a candidate change that speeds something up while
    breaking tests scores worse here, so it cannot be accepted on the strength
    of its latency win alone.
    """
    root = Path(project_root).resolve()
    args = pytest_args or ["-q", "--no-header", "-p", "no:cacheprovider"]

    def run_suite() -> float:
        # The interpreter is resolved via sys.executable rather than a bare name
        # so the benchmark runs in the same environment as its caller and does
        # not depend on PATH resolution.
        command = [sys.executable, "-m", "pytest", *args]
        try:
            completed = subprocess.run(  # noqa: S603 - fixed command, no shell
                command,
                cwd=root,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired:
            logger.warning("pytest_suite_benchmark_timeout", root=str(root))
            return 0.0

        passed, failed = _parse_pytest_counts(completed.stdout + completed.stderr)
        total = passed + failed
        return passed / total if total else 0.0

    return Benchmark(
        name="test_pass_rate",
        run=run_suite,
        unit="fraction",
        higher_is_better=True,
        # The suite is deterministic and slow, so repeated trials would cost
        # minutes to re-derive an identical number.
        trials=1,
        warmup=0,
        metadata={"project_root": str(root)},
    )


def _parse_pytest_counts(output: str) -> tuple[int, int]:
    """
    Extract passed and failed counts from pytest's summary line.

    Parsing text output is unattractive but avoids requiring the target project
    to install a reporting plugin merely to be measurable.
    """
    import re

    passed = failed = 0
    for match in re.finditer(r"(\d+) (passed|failed|error|errors)", output):
        count = int(match.group(1))
        if match.group(2) == "passed":
            passed = count
        else:
            failed += count
    return passed, failed


async def run_benchmarks(benchmarks: list[Benchmark]) -> dict[str, BenchmarkResult]:
    """
    Execute benchmarks sequentially and collect results by name.

    Sequential execution is deliberate: running timing-sensitive benchmarks
    concurrently would have them contend for CPU and inflate each other's
    latencies.
    """
    results: dict[str, BenchmarkResult] = {}
    for benchmark in benchmarks:
        result = await benchmark.execute()
        results[benchmark.name] = result
        logger.info(
            "benchmark_measured",
            benchmark=result.name,
            score=round(result.score, 6),
            unit=result.unit,
            trials=len(result.samples),
            succeeded=result.succeeded,
        )
    return results


def normalized_score(result: BenchmarkResult) -> float:
    """
    Express a result so that larger is always better.

    Latency-style benchmarks are inverted rather than negated so that the
    resulting value stays positive and percentage improvements remain meaningful.
    """
    if result.higher_is_better:
        return result.score
    return 1.0 / result.score if result.score > 0 else 0.0
