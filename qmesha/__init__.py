"""
QMesha — MCP-native agent middleware with governance enforced in code.

An agent permitted to spend money and call external tools needs its limits
enforced rather than described. QMesha provides:

- A policy engine that refuses over-limit actions before they run, enforces a
  cumulative ceiling, and escalates to human approval. Refused and escalated
  spends are not recorded against budgets.
- A specification-conformant Model Context Protocol client (revision
  2026-07-28, with negotiation fallback to the 2025 revisions) over stdio and
  Streamable HTTP.
- Local-first memory: a Markdown vault is the source of truth and stays
  readable without QMesha; vector and graph indices are derived from it.
- Multi-role deliberation in which each vote records whether a model or a
  keyword fallback produced it, and any decision containing a fallback vote is
  flagged degraded rather than presented as reasoning.

Several peripheral modules (commerce, agent mail, agent rental, subscriptions)
ship as modelled interfaces rather than working integrations. See the
implementation status table in README.md.
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _package_version

try:
    # Single source of truth is the version in pyproject.toml. Reading it here
    # avoids the drift that comes from restating it in several modules; this
    # value is also what the MCP client reports to every server it connects to.
    __version__ = _package_version("qmesha")
except PackageNotFoundError:  # pragma: no cover - running from a source tree
    __version__ = "0.0.0+unknown"

__author__ = "CHIMERA1B"

from qmesha.orchestrator import QMeshaOrchestrator

__all__ = ["QMeshaOrchestrator", "__version__"]
