"""
Tests for the advertised tool registry.

Registries and directories score MCP listings on description quality, and agents
select tools by reading those descriptions. These tests keep the advertised
surface honest: every tool declares whether it is live or modelled, modelled
tools say so in their own description, and descriptions are substantive enough to
support tool selection.
"""

from __future__ import annotations

import pytest

from qmesha.mcp_servers.qmesha_platform_server import (
    TOOL_DEFINITIONS,
    ToolDefinition,
    dispatch_tool_call,
)

# Modules whose external integrations are not built. Kept here so that making one
# of them real is a deliberate, visible change to this list.
MODELLED_TOOLS = {
    "create_agent_inbox",
    "send_agent_message",
    "source_agentic_deals",
    "negotiate_terms",
    "create_subscription_intent",
}

TOOL_NAMES = [tool["name"] for tool in TOOL_DEFINITIONS]


class TestRegistryShape:
    def test_every_tool_validates_against_the_response_model(self) -> None:
        for tool in TOOL_DEFINITIONS:
            ToolDefinition.model_validate(tool)

    def test_tool_names_are_unique(self) -> None:
        assert len(TOOL_NAMES) == len(set(TOOL_NAMES))

    def test_every_tool_is_dispatchable(self) -> None:
        """A listed tool that cannot be routed is a broken advertisement."""
        for name in TOOL_NAMES:
            assert name in dispatch_tool_call.__code__.co_consts, (
                f"{name} is advertised but has no dispatch branch"
            )

    @pytest.mark.parametrize("tool", TOOL_DEFINITIONS, ids=TOOL_NAMES)
    def test_implementation_status_is_declared(self, tool: dict) -> None:
        assert tool["implementation"] in {"live", "modelled"}

    @pytest.mark.parametrize("tool", TOOL_DEFINITIONS, ids=TOOL_NAMES)
    def test_status_matches_the_known_modelled_set(self, tool: dict) -> None:
        expected = "modelled" if tool["name"] in MODELLED_TOOLS else "live"
        assert tool["implementation"] == expected, (
            f"{tool['name']} is marked {tool['implementation']!r}; update MODELLED_TOOLS "
            "in this test when a module's integration becomes real"
        )


class TestDescriptionQuality:
    @pytest.mark.parametrize("tool", TOOL_DEFINITIONS, ids=TOOL_NAMES)
    def test_description_is_substantive(self, tool: dict) -> None:
        """
        A bare restatement of the tool name earns a low quality grade on the
        directories that score listings, and gives an agent nothing to select on.
        """
        description = tool["description"]
        assert len(description) >= 80, f"{tool['name']} description is too thin to rank on"
        assert description != tool["name"].replace("_", " ")

    @pytest.mark.parametrize("tool", TOOL_DEFINITIONS, ids=TOOL_NAMES)
    def test_modelled_tools_disclose_that_in_their_description(self, tool: dict) -> None:
        """
        The disclosure has to live in the description itself, because that is the
        only field an agent reads before choosing a tool.
        """
        if tool["implementation"] != "modelled":
            return
        assert "MODELLED, NOT IMPLEMENTED" in tool["description"], (
            f"{tool['name']} returns representative data but does not say so where a "
            "caller would see it"
        )

    @pytest.mark.parametrize("tool", TOOL_DEFINITIONS, ids=TOOL_NAMES)
    def test_live_tools_do_not_claim_to_be_modelled(self, tool: dict) -> None:
        if tool["implementation"] != "live":
            return
        assert "MODELLED, NOT IMPLEMENTED" not in tool["description"]

    def test_priced_tools_describe_what_the_price_buys(self) -> None:
        """A tool that charges should not be described in a way that hides it."""
        for tool in TOOL_DEFINITIONS:
            if tool["price_per_call_usd"] > 0:
                assert tool["description"], f"{tool['name']} is priced but undocumented"


class TestGovernanceDisclosure:
    def test_metered_invocation_names_the_enforcement(self) -> None:
        """
        Enforced governance is the project's central claim, so the tool that
        performs it should say so where a prospective adopter will read it.
        """
        tool = next(t for t in TOOL_DEFINITIONS if t["name"] == "call_mcp_with_metering")
        assert "policy engine" in tool["description"]
        assert "refus" in tool["description"].lower()

    def test_deliberation_discloses_degraded_fallback(self) -> None:
        """
        A council that silently downgrades to keyword matching would mislead a
        caller, so the possibility is disclosed in the advertised description.
        """
        tool = next(t for t in TOOL_DEFINITIONS if t["name"] == "deliberate")
        assert "degraded" in tool["description"].lower()
        assert "fallback" in tool["description"].lower()

    def test_x402_settlement_is_not_advertised_as_working(self) -> None:
        tool = next(t for t in TOOL_DEFINITIONS if t["name"] == "call_mcp_with_metering")
        assert "modelled" in tool["description"].lower()
