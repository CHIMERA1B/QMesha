"""
Tests that the example scripts still work.

Examples rot silently. The previous set imported `AgenticVCTools`, `DealInfo`,
`AutoResearchLoop`, `ObsidianWikiTools`, and `CouncilRole` — five names that had
never existed in the codebase — so four of six scripts died on import. Nothing
caught it, because nothing ran them.

These tests execute each example as a subprocess with no model credential, which
is the configuration a reader trying the project for the first time is most
likely to be in. Any example that requires a credential to *run at all* is
therefore a failure here, which is intended: the examples are meant to
demonstrate the degraded path rather than crash without one.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"
EXAMPLE_SCRIPTS = sorted(EXAMPLES_DIR.glob("*.py"))


def test_examples_directory_is_not_empty():
    """Guards against the glob silently matching nothing and vacuously passing."""
    assert EXAMPLE_SCRIPTS, f"no examples found in {EXAMPLES_DIR}"


@pytest.mark.parametrize("script", EXAMPLE_SCRIPTS, ids=lambda p: p.name)
def test_example_runs_without_credentials(script: Path, monkeypatch: pytest.MonkeyPatch):
    """
    Every example completes successfully with no model credential configured.

    Run as a subprocess so that an example calling `asyncio.run` does not collide
    with the test session's own event loop.
    """
    environment = {
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "HOME": str(Path.home()),
        # Explicitly emptied rather than absent: the settings loader falls back to
        # OPENAI_API_KEY, so unsetting only the QMesha variable would leave an
        # ambient credential in play and turn this into a slow, paid test.
        "QMESHA_LLM_API_KEY": "",
        "OPENAI_API_KEY": "",
        "QMESHA_LOG_LEVEL": "ERROR",
    }

    result = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        timeout=120,
        env=environment,
        cwd=str(script.parent.parent),
        check=False,
    )

    assert result.returncode == 0, (
        f"{script.name} exited {result.returncode}\n"
        f"--- stdout ---\n{result.stdout[-2000:]}\n"
        f"--- stderr ---\n{result.stderr[-2000:]}"
    )
    assert result.stdout.strip(), f"{script.name} produced no output"


def test_governance_example_demonstrates_all_three_outcomes():
    """
    The governance example is only worth shipping if it shows a denial, an
    escalation, and a permitted spend. Three thresholds that all produce the same
    verdict would demonstrate nothing.
    """
    script = EXAMPLES_DIR / "01_spending_governance.py"
    result = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(EXAMPLES_DIR.parent),
        check=True,
    )

    for verdict in ("ALLOWED", "ESCALATED", "DENIED"):
        assert verdict in result.stdout, f"example never shows {verdict}"

    # The cumulative rule must be the one that fires, not the per-action limit
    # tripping twice, which is a mistake this example previously made.
    assert "ceiling" in result.stdout.lower()


def test_council_example_reports_degradation_without_a_credential():
    """
    Without a model the council must say so, rather than presenting keyword
    matching as deliberation.
    """
    script = EXAMPLES_DIR / "02_council_deliberation.py"
    result = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        timeout=120,
        env={
            "PATH": "/usr/bin:/bin:/usr/local/bin",
            "HOME": str(Path.home()),
            "QMESHA_LLM_API_KEY": "",
            "OPENAI_API_KEY": "",
            "QMESHA_LOG_LEVEL": "ERROR",
        },
        cwd=str(EXAMPLES_DIR.parent),
        check=True,
    )

    assert "DEGRADED" in result.stdout
    assert "heuristic" in result.stdout
