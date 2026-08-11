"""Tests for QMesha Obsidian Wiki tools."""

from pathlib import Path
from unittest.mock import patch

import pytest

from qmesha.tools.obsidian_wiki_tools import (
    create_wiki_page,
    lint_wiki,
    query_wiki_graph,
)


@pytest.fixture
def temp_vault(tmp_path):
    """Create a temporary vault for testing."""
    vault = tmp_path / "test_vault"
    vault.mkdir()
    (vault / "Experiments").mkdir()
    (vault / "Councils").mkdir()
    return vault


class TestWikiPageCreation:
    """Test wiki page creation."""

    @pytest.mark.asyncio
    async def test_create_basic_page(self, temp_vault):
        with patch("qmesha.tools.obsidian_wiki_tools.settings") as mock_settings:
            mock_settings.obsidian_vault_path = temp_vault

            result = await create_wiki_page(
                title="Test Page",
                content="# Hello\n\nThis is a test.",
            )
            assert result["status"] == "created"
            assert result["title"] == "Test Page"
            assert Path(result["path"]).exists()

    @pytest.mark.asyncio
    async def test_create_page_with_tags(self, temp_vault):
        with patch("qmesha.tools.obsidian_wiki_tools.settings") as mock_settings:
            mock_settings.obsidian_vault_path = temp_vault

            result = await create_wiki_page(
                title="Tagged Page",
                content="Content here",
                tags=["test", "experiment"],
            )
            assert result["tags"] == ["test", "experiment"]

    @pytest.mark.asyncio
    async def test_create_page_in_folder(self, temp_vault):
        with patch("qmesha.tools.obsidian_wiki_tools.settings") as mock_settings:
            mock_settings.obsidian_vault_path = temp_vault

            result = await create_wiki_page(
                title="Experiment 1",
                content="Results here",
                folder="Experiments",
            )
            assert "Experiments" in result["path"]

    @pytest.mark.asyncio
    async def test_create_page_with_links(self, temp_vault):
        with patch("qmesha.tools.obsidian_wiki_tools.settings") as mock_settings:
            mock_settings.obsidian_vault_path = temp_vault

            result = await create_wiki_page(
                title="Linked Page",
                content="Content",
                links=["Other Page", "Another Page"],
            )
            # Read the file and check for wikilinks
            content = Path(result["path"]).read_text()
            assert "[[Other Page]]" in content
            assert "[[Another Page]]" in content


class TestWikiSearch:
    """Test wiki search functionality."""

    @pytest.mark.asyncio
    async def test_search_finds_matching_pages(self, temp_vault):
        with patch("qmesha.tools.obsidian_wiki_tools.settings") as mock_settings:
            mock_settings.obsidian_vault_path = temp_vault

            # Create some pages
            await create_wiki_page("Quantum Computing", "Quantum bits and entanglement")
            await create_wiki_page("Classical Computing", "Traditional binary computing")

            results = await query_wiki_graph("quantum")
            assert len(results) >= 1
            assert any("Quantum" in r["title"] for r in results)

    @pytest.mark.asyncio
    async def test_search_empty_vault(self, temp_vault):
        with patch("qmesha.tools.obsidian_wiki_tools.settings") as mock_settings:
            mock_settings.obsidian_vault_path = temp_vault

            results = await query_wiki_graph("nonexistent")
            assert results == []


class TestWikiLint:
    """Test wiki linting."""

    @pytest.mark.asyncio
    async def test_lint_clean_vault(self, temp_vault):
        with patch("qmesha.tools.obsidian_wiki_tools.settings") as mock_settings:
            mock_settings.obsidian_vault_path = temp_vault

            result = await lint_wiki()
            assert result["total_pages"] == 0
            assert result["status"] == "clean"

    @pytest.mark.asyncio
    async def test_lint_detects_broken_links(self, temp_vault):
        with patch("qmesha.tools.obsidian_wiki_tools.settings") as mock_settings:
            mock_settings.obsidian_vault_path = temp_vault

            # Create page with broken link
            await create_wiki_page(
                "Page With Broken Link",
                "See [[Nonexistent Page]] for details",
            )

            result = await lint_wiki()
            assert "Nonexistent Page" in result["issues"]["broken_links"]
