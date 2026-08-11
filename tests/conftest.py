"""
Shared test fixtures and configuration.

The suite is split by cost and determinism. Unit tests run offline against
:class:`FakeLLMClient` and must be fast and repeatable, so they never contact a
provider. Tests that genuinely exercise a live model or a network service are
marked ``integration`` and are deselected by default; run them with
``pytest -m integration`` once credentials are configured.

Keeping that boundary strict is what makes the suite useful in CI: a test that
silently depends on a paid API turns a red build into an ambiguous signal.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

# ═══════════════════════════════════════════════════════════════
# Markers
# ═══════════════════════════════════════════════════════════════


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "integration: requires live credentials or network access; deselected by default",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """
    Skip integration tests unless explicitly requested or credentials exist.

    Selecting them requires either ``-m integration`` or a configured key, so a
    contributor without credentials still gets a green suite rather than a wall
    of authentication errors that obscure real failures.
    """
    explicitly_selected = "integration" in (config.getoption("-m") or "")
    has_credential = bool(os.getenv("QMESHA_LLM_API_KEY") or os.getenv("OPENAI_API_KEY"))
    if explicitly_selected or has_credential:
        return
    skip = pytest.mark.skip(reason="integration test: no LLM credential configured")
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip)


# ═══════════════════════════════════════════════════════════════
# Environment
# ═══════════════════════════════════════════════════════════════


# Environment variables that can grant model access. Every one must be cleared
# for unit tests, since the client falls back through all of them in turn.
_CREDENTIAL_VARS = (
    "QMESHA_LLM_API_KEY",
    "OPENAI_API_KEY",
    "QMESHA_LLM_BASE_URL",
    "OPENAI_API_BASE",
)


@pytest.fixture(autouse=True)
def test_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Path:
    """
    Isolate each test in a temporary vault with predictable policy thresholds.

    Model credentials are removed from the environment for unit tests so that an
    ambient key cannot turn an offline test into a slow, paid network call. This
    matters more than it sounds: the failure is silent, since the test still
    passes, it merely stops testing what it claims to and starts costing money.
    Integration tests keep their credentials.
    """
    from qmesha.config import settings

    if "integration" not in request.keywords:
        for variable in _CREDENTIAL_VARS:
            monkeypatch.delenv(variable, raising=False)
        monkeypatch.setattr(settings, "llm_api_key", None, raising=False)
        monkeypatch.setattr(settings, "llm_base_url", None, raising=False)

    # `settings` is a module-level singleton constructed at import time, so by the
    # time a test runs the environment has already been parsed and setting an
    # environment variable here would have no effect. Every value below is
    # therefore patched on the instance that the code under test actually reads.
    #
    # This is not a cosmetic distinction. When only the environment was patched,
    # anything touching the wiki wrote into the operator's real configured vault
    # instead of a temporary one, so running the suite quietly deposited
    # generated notes in a directory holding genuine content.
    vault = tmp_path / "vault"
    overrides: dict[str, object] = {
        "obsidian_vault_path": vault,
        "obsidian_enable_git_sync": False,
        "chroma_persist_dir": str(tmp_path / "chroma"),
        "log_level": "DEBUG",
        "hotl_enabled": True,
        "vc_escrow_enabled": True,
        "max_spend_per_action_usd": 50.0,
        "require_human_approval_above_usd": 25.0,
        "max_cumulative_spend_usd": 1000.0,
    }
    for attribute, value in overrides.items():
        monkeypatch.setattr(settings, attribute, value, raising=False)

    # Kept in sync for any code path that re-reads the environment directly.
    monkeypatch.setenv("QMESHA_OBSIDIAN_VAULT_PATH", str(vault))
    monkeypatch.setenv("QMESHA_CHROMA_PERSIST_DIR", str(tmp_path / "chroma"))

    for folder in ("Experiments", "Councils", "Self_Improvement"):
        (vault / folder).mkdir(parents=True, exist_ok=True)
    return tmp_path


@pytest.fixture(autouse=True)
def reset_shared_state() -> Iterator[None]:
    """
    Clear process-wide singletons and ledgers between tests.

    The policy engine is deliberately a shared singleton in production so that
    rate limits cannot be evaded, but that same sharing would leak spend history
    across tests and make results order-dependent. The LLM client is reset for
    the same reason: it caches the credential it was constructed with.
    """
    from qmesha.llm import reset_llm_client
    from qmesha.policy_engine import reset_policy_engine
    from qmesha.tools import commerce_tools

    def clear() -> None:
        reset_policy_engine()
        reset_llm_client()
        commerce_tools._usage_ledger.clear()
        commerce_tools._budget_spent.clear()

    clear()
    yield
    clear()


# ═══════════════════════════════════════════════════════════════
# Fake LLM
# ═══════════════════════════════════════════════════════════════


class FakeLLMClient:
    """
    A deterministic stand-in for :class:`qmesha.llm.LLMClient`.

    Responses are supplied per test, either as a fixed payload or as a callable
    inspecting the messages, which allows a test to assert on how the component
    reacts to a specific model verdict rather than on whatever a live model
    happened to say. Calls are recorded so tests can assert that a component
    actually consulted the model, and with what prompt.
    """

    def __init__(
        self,
        json_response: Any = None,
        text_response: str = "",
        available: bool = True,
        model: str = "fake-model",
        raise_error: Exception | None = None,
    ) -> None:
        self._json_response = json_response
        self._text_response = text_response
        self.available = available
        self.model = model
        self._raise_error = raise_error
        self.calls: list[dict[str, Any]] = []

    async def complete(self, messages: list[dict[str, Any]], **kwargs: Any) -> Any:
        from qmesha.llm import LLMResponse, TokenUsage

        self.calls.append({"kind": "complete", "messages": messages, **kwargs})
        if self._raise_error is not None:
            raise self._raise_error
        return LLMResponse(
            content=self._text_response,
            model=self.model,
            usage=TokenUsage(prompt_tokens=1, completion_tokens=1, total_tokens=2),
            finish_reason="stop",
        )

    async def complete_json(self, messages: list[dict[str, Any]], **kwargs: Any) -> Any:
        self.calls.append({"kind": "complete_json", "messages": messages, **kwargs})
        if self._raise_error is not None:
            raise self._raise_error
        response = self._json_response
        if callable(response):
            return response(messages)
        return response


@pytest.fixture
def fake_llm() -> type[FakeLLMClient]:
    """Expose the fake client class for tests to instantiate with their own payload."""
    return FakeLLMClient


@pytest.fixture
def approving_llm() -> FakeLLMClient:
    """A fake model that approves whatever it is shown, with a stated reason."""
    return FakeLLMClient(
        json_response={
            "decision": "approve",
            "confidence": 0.82,
            "reasoning": "The proposal is well-scoped and the risks are bounded.",
            "key_risk": "none",
        }
    )


@pytest.fixture
def rejecting_llm() -> FakeLLMClient:
    """A fake model that rejects whatever it is shown, citing a specific risk."""
    return FakeLLMClient(
        json_response={
            "decision": "reject",
            "confidence": 0.91,
            "reasoning": "The proposal removes a control without a compensating measure.",
            "key_risk": "Unbounded financial exposure with no rollback path.",
        }
    )


@pytest.fixture
def live_llm() -> Any:
    """
    A real client for integration tests, skipped when no credential is present.
    """
    from qmesha.llm import LLMClient

    client = LLMClient()
    if not client.available:
        pytest.skip("no LLM credential configured")
    return client
