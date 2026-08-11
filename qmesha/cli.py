"""
QMesha CLI — Command-line interface for the QMesha platform.

Commands:
- run-orchestrator: Process a goal through the orchestration pipeline
- serve: Start the Platform MCP Server
- research: Run an AutoResearch loop
- council: Convene a QMeshaCouncil deliberation
- wiki: Manage the Obsidian Wiki
- status: Show platform status
"""

from __future__ import annotations

import asyncio
from typing import Any

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

app = typer.Typer(
    name="qmesha",
    help="QMesha — The Open Agentic Platform CLI",
    add_completion=True,
)
console = Console()


def _enable_verbose_logging() -> None:
    """
    Lower the log threshold to DEBUG for the current process.

    Structlog is configured from settings at import time, so raising verbosity
    means reconfiguring the standard library root logger that it writes through.
    """
    import logging

    logging.basicConfig(level=logging.DEBUG, force=True)
    logging.getLogger("qmesha").setLevel(logging.DEBUG)


# ═══════════════════════════════════════════════════════════════
# Orchestrator Commands
# ═══════════════════════════════════════════════════════════════


@app.command("run")
def run_orchestrator(
    goal: str = typer.Argument(..., help="The goal to process"),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Enable verbose output"),
) -> None:
    """Process a goal through the QMesha orchestration pipeline."""
    from qmesha.orchestrator import QMeshaOrchestrator

    if verbose:
        _enable_verbose_logging()

    console.print(Panel(f"[bold blue]Goal:[/] {goal}", title="QMesha Orchestrator"))

    async def _run() -> dict[str, Any]:
        orchestrator = QMeshaOrchestrator()
        return await orchestrator.handle_goal(goal)

    result = asyncio.run(_run())

    # Display results
    table = Table(title="Orchestration Result")
    table.add_column("Field", style="cyan")
    table.add_column("Value", style="green")

    for key, value in result.items():
        table.add_row(str(key), str(value))

    console.print(table)


@app.command("serve")
def serve(
    # Binding all interfaces is the container-friendly default; override with
    # --host 127.0.0.1 to restrict the server to the local machine.
    host: str = typer.Option("0.0.0.0", "--host", "-h", help="Server host"),  # noqa: S104
    port: int = typer.Option(8402, "--port", "-p", help="Server port"),
    reload: bool = typer.Option(False, "--reload", help="Enable auto-reload"),
) -> None:
    """Start the QMesha Platform MCP Server."""
    import uvicorn

    console.print(
        Panel(
            f"[bold green]Starting MCP Server[/]\n"
            f"Host: {host}\n"
            f"Port: {port}\n"
            f"URL: http://{host}:{port}",
            title="QMesha Platform Server",
        )
    )

    uvicorn.run(
        "qmesha.mcp_servers.qmesha_platform_server:app",
        host=host,
        port=port,
        reload=reload,
    )


# ═══════════════════════════════════════════════════════════════
# Research Commands
# ═══════════════════════════════════════════════════════════════


@app.command("research")
def research(
    directive: str = typer.Argument(..., help="Research directive"),
    target: str = typer.Option("main", "--target", "-t", help="Target module"),
    iterations: int = typer.Option(5, "--iterations", "-i", help="Max iterations"),
) -> None:
    """Run an AutoResearch self-improvement loop."""
    from qmesha.self_opt.autoresearch_loop import run_autoresearch_loop

    console.print(
        Panel(
            f"[bold yellow]Directive:[/] {directive}\n"
            f"[bold yellow]Target:[/] {target}\n"
            f"[bold yellow]Max Iterations:[/] {iterations}",
            title="AutoResearch Loop",
        )
    )

    async def _run() -> dict[str, Any]:
        return await run_autoresearch_loop(
            research_directive=directive,
            target_module=target,
            max_iterations=iterations,
        )

    result = asyncio.run(_run())

    table = Table(title="Research Results")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="green")

    for key, value in result.items():
        table.add_row(str(key), str(value))

    console.print(table)


# ═══════════════════════════════════════════════════════════════
# Council Commands
# ═══════════════════════════════════════════════════════════════


@app.command("council")
def council(
    topic: str = typer.Argument(..., help="Topic to deliberate"),
    size: int = typer.Option(
        0,
        "--size",
        "-s",
        help="Number of roles to seat (0 seats every available role)",
    ),
) -> None:
    """Convene a QMeshaCouncil deliberation."""
    from qmesha.agents.meta_agent import AgentRole, QMeshaCouncil

    available = list(AgentRole)
    if size < 0:
        console.print("[bold red]Council size cannot be negative.[/]")
        raise typer.Exit(code=2)
    if size > len(available):
        console.print(
            f"[bold red]Council size {size} exceeds the {len(available)} available roles.[/]"
        )
        raise typer.Exit(code=2)

    roles = available[:size] if size else available

    console.print(
        Panel(
            f"[bold magenta]Topic:[/] {topic}\n"
            f"[bold magenta]Seated:[/] {', '.join(r.value for r in roles)}",
            title="QMesha Council",
        )
    )

    async def _run() -> dict[str, Any]:
        council_instance = QMeshaCouncil(roles=roles)
        return await council_instance.deliberate(topic=topic)

    result = asyncio.run(_run())

    # Display decision
    outcome_color = "green" if result.get("outcome") == "approved" else "red"
    console.print(
        f"\n[bold {outcome_color}]Decision: {result.get('outcome', 'unknown').upper()}[/]"
    )
    console.print(f"Consensus Score: {result.get('consensus_score', 0):.2%}")
    if result.get("degraded"):
        console.print(
            "[bold yellow]Warning:[/] at least one vote came from the heuristic "
            "fallback rather than a model. Treat this decision as low-confidence."
        )
    console.print(f"Reasoning: {result.get('reasoning_summary', '')}")


# ═══════════════════════════════════════════════════════════════
# Wiki Commands
# ═══════════════════════════════════════════════════════════════


wiki_app = typer.Typer(help="Obsidian Wiki management commands")
app.add_typer(wiki_app, name="wiki")


@wiki_app.command("search")
def wiki_search(
    query: str = typer.Argument(..., help="Search query"),
    limit: int = typer.Option(10, "--limit", "-l", help="Max results"),
) -> None:
    """Search the Obsidian Wiki knowledge graph."""
    from qmesha.tools.obsidian_wiki_tools import query_wiki_graph

    async def _run() -> list[dict[str, Any]]:
        return await query_wiki_graph(query=query, max_results=limit)

    results = asyncio.run(_run())

    if not results:
        console.print("[yellow]No results found.[/]")
        return

    table = Table(title=f"Wiki Search: '{query}'")
    table.add_column("Title", style="cyan")
    table.add_column("Score", style="green")
    table.add_column("Path", style="dim")

    for r in results:
        table.add_row(r["title"], f"{r['score']:.3f}", r.get("path", ""))

    console.print(table)


@wiki_app.command("lint")
def wiki_lint() -> None:
    """Run quality checks on the Obsidian Wiki vault."""
    from qmesha.tools.obsidian_wiki_tools import lint_wiki

    result = asyncio.run(lint_wiki())

    status_color = "green" if result["status"] == "clean" else "yellow"
    console.print(
        Panel(
            f"[bold {status_color}]Status: {result['status']}[/]\n"
            f"Total Pages: {result['total_pages']}\n"
            f"Total Issues: {result['total_issues']}",
            title="Wiki Lint Results",
        )
    )

    if result["total_issues"] > 0:
        for issue_type, items in result["issues"].items():
            if items:
                console.print(f"\n[yellow]{issue_type}:[/]")
                for item in items[:10]:
                    console.print(f"  - {item}")


@wiki_app.command("create")
def wiki_create(
    title: str = typer.Argument(..., help="Page title"),
    content: str = typer.Option("", "--content", "-c", help="Page content"),
    folder: str = typer.Option("", "--folder", "-f", help="Target folder"),
    # Calling typer.Option in the default is the documented Typer idiom.
    tags: list[str] | None = typer.Option(None, "--tag", "-t", help="Tags"),  # noqa: B008
) -> None:
    """Create a new wiki page."""
    from qmesha.tools.obsidian_wiki_tools import create_wiki_page

    async def _run() -> dict[str, Any]:
        return await create_wiki_page(
            title=title,
            content=content or f"# {title}\n\nCreated via CLI.",
            folder=folder,
            tags=tags,
        )

    result = asyncio.run(_run())
    console.print(f"[green]Created:[/] {result['path']}")


# ═══════════════════════════════════════════════════════════════
# Status Command
# ═══════════════════════════════════════════════════════════════


@app.command("status")
def status() -> None:
    """Show QMesha platform status."""
    from qmesha.config import settings
    from qmesha.llm import get_llm_client

    yes, no = "✓ Configured", "✗ Not configured"

    table = Table(title="QMesha Platform Status")
    table.add_column("Component", style="cyan")
    table.add_column("Status", style="green")
    table.add_column("Details", style="dim")

    # The platform reaches every model through one OpenAI-compatible endpoint,
    # so status reports that client rather than per-provider credentials.
    llm = get_llm_client()
    table.add_row(
        "LLM",
        yes if llm.available else "✗ No credential",
        f"{settings.llm_model} via {llm.base_url or 'default endpoint'}",
    )
    table.add_row(
        "Council model",
        "✓ Override set" if settings.llm_council_model else "Using default",
        settings.llm_council_model or settings.llm_model,
    )
    table.add_row(
        "MCP servers",
        f"{len(settings.mcp_servers)} registered" if settings.mcp_servers else "None registered",
        ", ".join(settings.mcp_servers) or "set QMESHA_MCP_SERVERS to add",
    )
    table.add_row(
        "AgentMail",
        yes if settings.agentmail_api_key else no,
        settings.agentmail_base_url,
    )
    table.add_row(
        "x402",
        yes if settings.x402_wallet_address else no,
        settings.x402_network,
    )
    table.add_row("Stripe", yes if settings.stripe_api_key else no, "")
    table.add_row(
        "Obsidian vault",
        "✓ Exists" if settings.obsidian_vault_path.exists() else "✗ Not found",
        str(settings.obsidian_vault_path),
    )
    table.add_row(
        "Governance",
        "✓ Enabled" if settings.hotl_enabled else "✗ Disabled",
        f"${settings.max_spend_per_action_usd}/action, "
        f"${settings.max_cumulative_spend_usd} cumulative, "
        f"approval above ${settings.require_human_approval_above_usd}",
    )
    table.add_row(
        "MCP server",
        "✓ Authenticated" if settings.mcp_api_key else "✗ No API key",
        f"{settings.mcp_server_host}:{settings.mcp_server_port}",
    )

    console.print(table)
    console.print(f"\n[bold]Version:[/] {settings.version}")

    if not llm.available:
        console.print(
            "\n[yellow]No LLM credential found.[/] Council deliberation and "
            "AutoResearch will fall back to heuristics and report themselves as "
            "degraded. Set QMESHA_LLM_API_KEY to enable model-backed reasoning."
        )
    if not settings.mcp_api_key and not settings.mcp_allow_unauthenticated:
        console.print(
            "[yellow]MCP server has no API key.[/] It will refuse requests until "
            "QMESHA_MCP_API_KEY is set."
        )


# ═══════════════════════════════════════════════════════════════
# Entry Point
# ═══════════════════════════════════════════════════════════════


if __name__ == "__main__":
    app()
