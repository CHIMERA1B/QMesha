"""
Tests for the command-line interface.

The CLI previously had no coverage at all, and as a result `qmesha status`
shipped in a state where it raised ``AttributeError`` on every invocation: it
read configuration fields that had been removed. Two flags were also accepted and
then ignored. Both classes of defect are invisible to unit tests of the library
and obvious the moment a command is actually invoked, so these tests exercise
every command through Typer's runner.

Underlying operations are patched out. The purpose here is to verify the
interface layer — argument handling, validation, exit codes, and rendering —
rather than to re-test the subsystems each command delegates to.
"""

from __future__ import annotations

from typing import Any

import pytest
from typer.testing import CliRunner

from qmesha.cli import app

runner = CliRunner()


@pytest.fixture
def cli_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep commands away from the network and the real vault."""
    monkeypatch.setenv("QMESHA_LLM_API_KEY", "")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)


# ═══════════════════════════════════════════════════════════════
# Top level
# ═══════════════════════════════════════════════════════════════


class TestTopLevel:
    def test_help_lists_every_command(self):
        result = runner.invoke(app, ["--help"])
        assert result.exit_code == 0
        for command in ("run", "serve", "research", "council", "status", "wiki"):
            assert command in result.output

    def test_unknown_command_is_rejected(self):
        result = runner.invoke(app, ["definitely-not-a-command"])
        assert result.exit_code != 0


# ═══════════════════════════════════════════════════════════════
# status
# ═══════════════════════════════════════════════════════════════


class TestStatusCommand:
    def test_status_runs_and_reports_components(self, cli_env):
        """
        A regression test for the crash described in the module docstring.

        The command reads a broad slice of configuration, so invoking it is an
        effective check that the settings it names still exist.
        """
        result = runner.invoke(app, ["status"])
        assert result.exit_code == 0, result.output
        assert "QMesha Platform Status" in result.output
        for row in ("LLM", "Governance", "Obsidian vault", "MCP server"):
            assert row in result.output

    def test_status_warns_when_no_credential_is_configured(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An operator should be told that reasoning will be degraded."""
        from qmesha import llm as llm_module

        monkeypatch.setattr(llm_module, "_shared_client", None, raising=False)
        monkeypatch.setattr(llm_module.settings, "llm_api_key", "", raising=False)
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.setenv("QMESHA_LLM_API_KEY", "")

        result = runner.invoke(app, ["status"])
        assert result.exit_code == 0, result.output
        assert "No LLM credential found" in result.output

    def test_status_reports_version(self, cli_env):
        result = runner.invoke(app, ["status"])
        assert "Version:" in result.output


# ═══════════════════════════════════════════════════════════════
# council
# ═══════════════════════════════════════════════════════════════


class TestCouncilCommand:
    def _patch_deliberation(
        self,
        monkeypatch: pytest.MonkeyPatch,
        payload: dict[str, Any],
        captured: dict[str, Any] | None = None,
    ) -> None:
        from qmesha.agents import meta_agent

        class StubCouncil:
            def __init__(self, roles: Any = None, **_: Any) -> None:
                if captured is not None:
                    captured["roles"] = roles

            async def deliberate(self, topic: str, **_: Any) -> dict[str, Any]:
                if captured is not None:
                    captured["topic"] = topic
                return payload

        monkeypatch.setattr(meta_agent, "QMeshaCouncil", StubCouncil)

    def test_reports_an_approved_outcome(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._patch_deliberation(
            monkeypatch,
            {
                "outcome": "approved",
                "consensus_score": 0.83,
                "reasoning_summary": "Broad support across roles.",
                "degraded": False,
            },
        )
        result = runner.invoke(app, ["council", "Adopt structured logging"])
        assert result.exit_code == 0, result.output
        assert "APPROVED" in result.output
        assert "83" in result.output

    def test_degraded_decisions_are_flagged_to_the_operator(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """
        A heuristic decision must not be presented as if it were deliberated.
        """
        self._patch_deliberation(
            monkeypatch,
            {
                "outcome": "rejected",
                "consensus_score": 0.2,
                "reasoning_summary": "Keyword match only.",
                "degraded": True,
            },
        )
        result = runner.invoke(app, ["council", "Spend the treasury"])
        assert result.exit_code == 0, result.output
        assert "heuristic" in result.output.lower()

    def test_size_flag_actually_limits_the_seated_roles(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """
        The flag was previously accepted and ignored, so the council always sat
        at full strength regardless of what the operator asked for.
        """
        captured: dict[str, Any] = {}
        self._patch_deliberation(
            monkeypatch,
            {"outcome": "approved", "consensus_score": 1.0, "reasoning_summary": ""},
            captured,
        )
        result = runner.invoke(app, ["council", "Topic", "--size", "2"])
        assert result.exit_code == 0, result.output
        assert captured["roles"] is not None
        assert len(captured["roles"]) == 2

    def test_omitting_size_seats_every_role(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from qmesha.agents.meta_agent import AgentRole

        captured: dict[str, Any] = {}
        self._patch_deliberation(
            monkeypatch,
            {"outcome": "approved", "consensus_score": 1.0, "reasoning_summary": ""},
            captured,
        )
        result = runner.invoke(app, ["council", "Topic"])
        assert result.exit_code == 0, result.output
        assert len(captured["roles"]) == len(list(AgentRole))

    def test_negative_size_is_rejected(self):
        result = runner.invoke(app, ["council", "Topic", "--size", "-1"])
        assert result.exit_code == 2
        assert "negative" in result.output.lower()

    def test_size_beyond_available_roles_is_rejected(self):
        result = runner.invoke(app, ["council", "Topic", "--size", "99"])
        assert result.exit_code == 2
        assert "exceeds" in result.output.lower()

    def test_topic_is_required(self):
        result = runner.invoke(app, ["council"])
        assert result.exit_code != 0


# ═══════════════════════════════════════════════════════════════
# run
# ═══════════════════════════════════════════════════════════════


class TestRunCommand:
    def _patch_orchestrator(
        self, monkeypatch: pytest.MonkeyPatch, captured: dict[str, Any]
    ) -> None:
        from qmesha import orchestrator as orchestrator_module

        class StubOrchestrator:
            async def handle_goal(self, goal: str, **_: Any) -> dict[str, Any]:
                captured["goal"] = goal
                return {"goal_id": "abc123", "status": "completed", "cost_usd": 0.0}

        monkeypatch.setattr(orchestrator_module, "QMeshaOrchestrator", StubOrchestrator)

    def test_passes_the_goal_through_and_renders_the_result(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        captured: dict[str, Any] = {}
        self._patch_orchestrator(monkeypatch, captured)
        result = runner.invoke(app, ["run", "Summarise the changelog"])
        assert result.exit_code == 0, result.output
        assert captured["goal"] == "Summarise the changelog"
        assert "completed" in result.output

    def test_verbose_flag_raises_the_log_level(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """
        The flag was previously accepted and discarded, so `--verbose` produced
        no additional output whatsoever.
        """
        import logging

        captured: dict[str, Any] = {}
        self._patch_orchestrator(monkeypatch, captured)
        logging.getLogger("qmesha").setLevel(logging.WARNING)

        result = runner.invoke(app, ["run", "A goal", "--verbose"])
        assert result.exit_code == 0, result.output
        assert logging.getLogger("qmesha").level == logging.DEBUG

    def test_goal_is_required(self):
        result = runner.invoke(app, ["run"])
        assert result.exit_code != 0


# ═══════════════════════════════════════════════════════════════
# research
# ═══════════════════════════════════════════════════════════════


class TestResearchCommand:
    def test_forwards_directive_and_bounds(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from qmesha.self_opt import autoresearch_loop as loop_module

        captured: dict[str, Any] = {}

        async def stub_loop(**kwargs: Any) -> dict[str, Any]:
            captured.update(kwargs)
            return {"iterations": 2, "validated_hypotheses": 0}

        monkeypatch.setattr(loop_module, "run_autoresearch_loop", stub_loop)

        result = runner.invoke(
            app, ["research", "Reduce latency", "--target", "qmesha.llm", "--iterations", "3"]
        )
        assert result.exit_code == 0, result.output
        assert captured["research_directive"] == "Reduce latency"
        assert captured["target_module"] == "qmesha.llm"
        assert captured["max_iterations"] == 3


# ═══════════════════════════════════════════════════════════════
# wiki
# ═══════════════════════════════════════════════════════════════


class TestWikiCommands:
    def test_search_renders_hits(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from qmesha.tools import obsidian_wiki_tools as wiki

        async def stub_query(query: str, max_results: int = 10, **_: Any) -> list[dict[str, Any]]:
            return [{"title": "Governance", "score": 0.91, "path": "notes/governance.md"}]

        monkeypatch.setattr(wiki, "query_wiki_graph", stub_query)
        result = runner.invoke(app, ["wiki", "search", "governance"])
        assert result.exit_code == 0, result.output
        assert "Governance" in result.output

    def test_search_reports_no_results_without_crashing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from qmesha.tools import obsidian_wiki_tools as wiki

        async def stub_query(query: str, max_results: int = 10, **_: Any) -> list[dict[str, Any]]:
            return []

        monkeypatch.setattr(wiki, "query_wiki_graph", stub_query)
        result = runner.invoke(app, ["wiki", "search", "nothing-matches-this"])
        assert result.exit_code == 0, result.output
        assert "No results" in result.output

    def test_search_limit_is_forwarded(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from qmesha.tools import obsidian_wiki_tools as wiki

        captured: dict[str, Any] = {}

        async def stub_query(query: str, max_results: int = 10, **_: Any) -> list[dict[str, Any]]:
            captured["max_results"] = max_results
            return []

        monkeypatch.setattr(wiki, "query_wiki_graph", stub_query)
        result = runner.invoke(app, ["wiki", "search", "term", "--limit", "3"])
        assert result.exit_code == 0, result.output
        assert captured["max_results"] == 3

    def test_create_reports_the_written_path(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from qmesha.tools import obsidian_wiki_tools as wiki

        captured: dict[str, Any] = {}

        async def stub_create(**kwargs: Any) -> dict[str, Any]:
            captured.update(kwargs)
            return {"path": "notes/new-page.md"}

        monkeypatch.setattr(wiki, "create_wiki_page", stub_create)
        result = runner.invoke(app, ["wiki", "create", "New Page", "--tag", "alpha"])
        assert result.exit_code == 0, result.output
        assert "notes/new-page.md" in result.output
        assert captured["tags"] == ["alpha"]

    def test_create_supplies_default_content(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Omitting --content should still produce a usable page, not an empty one."""
        from qmesha.tools import obsidian_wiki_tools as wiki

        captured: dict[str, Any] = {}

        async def stub_create(**kwargs: Any) -> dict[str, Any]:
            captured.update(kwargs)
            return {"path": "notes/x.md"}

        monkeypatch.setattr(wiki, "create_wiki_page", stub_create)
        result = runner.invoke(app, ["wiki", "create", "Untitled Thoughts"])
        assert result.exit_code == 0, result.output
        assert "Untitled Thoughts" in captured["content"]

    def test_lint_summarises_vault_health(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from qmesha.tools import obsidian_wiki_tools as wiki

        async def stub_lint(**_: Any) -> dict[str, Any]:
            return {
                "status": "issues",
                "total_pages": 12,
                "total_issues": 2,
                "issues": {"orphans": ["notes/lonely.md"], "broken_links": []},
            }

        monkeypatch.setattr(wiki, "lint_wiki", stub_lint)
        result = runner.invoke(app, ["wiki", "lint"])
        assert result.exit_code == 0, result.output
        assert "12" in result.output
        assert "orphans" in result.output


# ═══════════════════════════════════════════════════════════════
# serve
# ═══════════════════════════════════════════════════════════════


class TestServeCommand:
    def test_binds_the_requested_host_and_port(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import uvicorn

        captured: dict[str, Any] = {}

        def stub_run(target: str, **kwargs: Any) -> None:
            captured["target"] = target
            captured.update(kwargs)

        monkeypatch.setattr(uvicorn, "run", stub_run)
        result = runner.invoke(app, ["serve", "--host", "127.0.0.1", "--port", "9001"])
        assert result.exit_code == 0, result.output
        assert captured["host"] == "127.0.0.1"
        assert captured["port"] == 9001
        assert "qmesha_platform_server:app" in captured["target"]
