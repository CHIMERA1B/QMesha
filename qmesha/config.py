"""
QMesha Configuration — Environment-based settings with Pydantic validation.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class QMeshaSettings(BaseSettings):
    """Central configuration for the QMesha platform."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="QMESHA_",
        case_sensitive=False,
        # Unrelated keys are ignored rather than rejected. `env_prefix` filters
        # process environment variables, but keys read from a .env file are not
        # filtered the same way, so forbidding extras means that any project
        # whose .env also holds unrelated settings (the normal case) would fail
        # at import time with a Pydantic traceback before QMesha runs at all.
        extra="ignore",
    )

    # ── Application ────────────────────────────────────────────
    app_name: str = "QMesha"
    version: str = "0.1.0"
    debug: bool = False
    log_level: str = "INFO"

    # ── LLM Providers ──────────────────────────────────────────
    # QMesha talks to models through a single OpenAI-compatible endpoint, so any
    # gateway (OpenAI, LiteLLM, vLLM, Ollama, OpenRouter) works by changing the
    # base URL rather than the code. See qmesha/llm.py.
    llm_api_key: str | None = None
    llm_base_url: str | None = None
    llm_model: str = "gpt-5-mini"

    # Model used for council deliberation, where reasoning quality matters more
    # than latency. Falls back to llm_model when unset.
    llm_council_model: str | None = None
    llm_reasoning_effort: str = "low"

    # Legacy provider-specific settings, retained for backwards compatibility.
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None

    # ── Obsidian Wiki Memory ───────────────────────────────────
    # Defaults to a working data directory, never into the packaged templates.
    # Pointing this at `templates/` would make ordinary runs write generated
    # notes back into the repository, which is how a set of machine-produced
    # artifacts once came to be committed as though they were sample content.
    # Start from the sample vault with: cp -r templates/vault data/vault
    obsidian_vault_path: Path = Path("./data/vault")
    obsidian_enable_git_sync: bool = True

    # ── Vector Store (ChromaDB) ────────────────────────────────
    chroma_persist_dir: str = "./.chroma_db"
    chroma_collection: str = "qmesha_memory"

    # ── Redis ──────────────────────────────────────────────────
    # Reserved for the durable approval queue on the roadmap. No code connects to
    # Redis yet, so nothing needs to be listening at this address; the client
    # library is deliberately not a dependency until it is actually used.
    # Reserved for the planned durable task queue. Nothing connects to Redis
    # today, so no Redis instance is required to run QMesha.
    redis_url: str = "redis://localhost:6379/0"

    # ── x402 Commerce ──────────────────────────────────────────
    x402_facilitator_url: str = "https://facilitator.x402.org"
    x402_wallet_address: str | None = None
    x402_network: str = "base-sepolia"

    # ── Stripe Payments ────────────────────────────────────────
    stripe_api_key: str | None = None
    stripe_webhook_secret: str | None = None

    # ── AgentMail ──────────────────────────────────────────────
    agentmail_api_key: str | None = None
    agentmail_base_url: str = "https://api.agentmail.to/v0"

    # ── Agentic Market ─────────────────────────────────────────
    agentic_market_url: str = "https://api.agentic.market"
    agentic_market_api_key: str | None = None

    # ── MCP Server ─────────────────────────────────────────────
    # Binding to all interfaces is intended: the server is normally run inside a
    # container and published by the orchestrator. Override for a local-only bind.
    mcp_server_host: str = "0.0.0.0"  # noqa: S104 - see comment above
    mcp_server_port: int = 8402

    # Browser origins permitted to call the server. Empty means no cross-origin
    # browser access, which is the correct default for a server whose endpoints
    # spend money: a wildcard origin combined with credentials would let any site
    # drive this API on behalf of a logged-in user.
    mcp_cors_allow_origins: list[str] = Field(default_factory=list)

    # Shared secret required in the X-QMesha-Key header. When unset the server
    # refuses to start unless explicitly allowed to run unauthenticated, so a
    # public deployment cannot accidentally expose paid endpoints.
    mcp_api_key: str | None = None
    mcp_allow_unauthenticated: bool = False

    # ── Policy Engine ──────────────────────────────────────────
    max_spend_per_action_usd: float = 5.00
    require_human_approval_above_usd: float = 50.00
    # Ceiling on total spend per caller. A per-action limit alone cannot stop
    # many small permissible spends from accumulating into a large one.
    max_cumulative_spend_usd: float = 100.00
    hotl_enabled: bool = True

    # ── MCP Servers ────────────────────────────────────────────
    # Declarative registry of MCP servers to discover tools from, given as JSON:
    #   QMESHA_MCP_SERVERS='{"time": {"command": ["uvx", "mcp-server-time"]},
    #                        "docs": {"url": "https://example.com/mcp"}}'
    mcp_servers: dict[str, dict[str, Any]] = Field(default_factory=dict)
    mcp_call_timeout_seconds: float = 60.0

    # ── AutoResearch ───────────────────────────────────────────
    autoresearch_max_iterations: int = 5
    autoresearch_improvement_threshold: float = 0.05

    # ── VC Layer ───────────────────────────────────────────────
    vc_escrow_enabled: bool = True
    vc_max_investment_usd: float = 10000.00


# Singleton instance
settings = QMeshaSettings()
