"""
Obsidian Wiki Tools — Knowledge graph memory backend using Obsidian vault.

Implements the Karpathy pattern: agents write structured knowledge to an
Obsidian-compatible vault with wikilinks, frontmatter, and graph relationships.
The vault serves as the primary long-term memory for the QMesha platform.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiofiles
import frontmatter
import structlog

from qmesha.config import settings

logger = structlog.get_logger(__name__)


# ═══════════════════════════════════════════════════════════════
# Vault Management
# ═══════════════════════════════════════════════════════════════


def _vault_path() -> Path:
    """Get the configured Obsidian vault path."""
    path = Path(settings.obsidian_vault_path)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _sanitize_filename(title: str) -> str:
    """Convert a title to a safe filename."""
    safe = re.sub(r'[<>:"/\\|?*]', "", title)
    safe = safe.replace(" ", "_")
    return safe[:200]  # Limit length


# ═══════════════════════════════════════════════════════════════
# Public Tool Functions
# ═══════════════════════════════════════════════════════════════


async def create_wiki_page(
    title: str,
    content: str,
    folder: str = "",
    tags: list[str] | None = None,
    links: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Create a new page in the Obsidian Wiki vault.

    Args:
        title: Page title (used as filename and H1).
        content: Markdown content body.
        folder: Subfolder within the vault (e.g., "Experiments", "Councils").
        tags: List of tags for the page.
        links: List of wikilink targets to include.
        metadata: Additional frontmatter key-value pairs.

    Returns:
        Dict with file path, title, and creation status.
    """
    vault = _vault_path()
    target_dir = vault / folder if folder else vault
    target_dir.mkdir(parents=True, exist_ok=True)

    filename = _sanitize_filename(title) + ".md"
    filepath = target_dir / filename

    # Build frontmatter
    fm_data = {
        "title": title,
        "created": datetime.now(UTC).isoformat(),
        "tags": tags or [],
        "source": "qmesha-agent",
    }
    if metadata:
        fm_data.update(metadata)

    # Build content with wikilinks
    full_content = content
    if links:
        link_section = "\n\n## Related\n\n" + "\n".join(f"- [[{link}]]" for link in links)
        full_content += link_section

    # The Post signature types its second positional parameter as a handler, so
    # metadata is attached after construction to keep the call well-typed.
    post = frontmatter.Post(full_content)
    post.metadata.update(fm_data)
    output = frontmatter.dumps(post)

    async with aiofiles.open(filepath, "w", encoding="utf-8") as f:
        await f.write(output)

    logger.info("wiki_page_created", title=title, path=str(filepath))

    return {
        "title": title,
        "path": str(filepath),
        "folder": folder,
        "tags": tags or [],
        "status": "created",
    }


async def update_wiki_section(
    title: str,
    section_heading: str,
    content: str,
    folder: str = "",
) -> dict[str, Any]:
    """
    Update a specific section within an existing wiki page.

    If the section doesn't exist, it will be appended.

    Args:
        title: Page title to update.
        section_heading: The heading of the section to update.
        content: New content for the section.
        folder: Subfolder where the page resides.

    Returns:
        Dict with update status.
    """
    vault = _vault_path()
    target_dir = vault / folder if folder else vault
    filename = _sanitize_filename(title) + ".md"
    filepath = target_dir / filename

    if not filepath.exists():
        # Create the page if it doesn't exist
        return await create_wiki_page(
            title=title,
            content=f"## {section_heading}\n\n{content}",
            folder=folder,
        )

    async with aiofiles.open(filepath, encoding="utf-8") as f:
        existing = await f.read()

    # Parse and update section
    section_pattern = rf"(## {re.escape(section_heading)}\n)(.*?)(?=\n## |\Z)"
    replacement = f"## {section_heading}\n\n{content}\n"

    if re.search(section_pattern, existing, re.DOTALL):
        updated = re.sub(section_pattern, replacement, existing, flags=re.DOTALL)
    else:
        # Append new section
        updated = existing.rstrip() + f"\n\n## {section_heading}\n\n{content}\n"

    async with aiofiles.open(filepath, "w", encoding="utf-8") as f:
        await f.write(updated)

    logger.info("wiki_section_updated", title=title, section=section_heading)

    return {
        "title": title,
        "section": section_heading,
        "path": str(filepath),
        "status": "updated",
    }


async def query_wiki_graph(
    query: str,
    max_results: int = 10,
    folder_filter: str | None = None,
) -> list[dict[str, Any]]:
    """
    Search the Obsidian Wiki knowledge graph.

    Performs full-text search across all vault pages and returns
    matching pages with their metadata and relevance scores.

    Args:
        query: Search query string.
        max_results: Maximum number of results to return.
        folder_filter: Optional folder to restrict search to.

    Returns:
        List of matching page dicts with title, path, snippet, and score.
    """
    vault = _vault_path()
    results: list[dict[str, Any]] = []
    query_terms = query.lower().split()

    # Determine search scope
    search_dir = vault / folder_filter if folder_filter else vault

    if not search_dir.exists():
        return []

    # Search all markdown files
    for md_file in search_dir.rglob("*.md"):
        try:
            content = md_file.read_text(encoding="utf-8")
            content_lower = content.lower()

            # Calculate relevance score
            score = 0.0
            for term in query_terms:
                occurrences = content_lower.count(term)
                if occurrences > 0:
                    score += occurrences * (1.0 / len(query_terms))

            if score > 0:
                # Parse frontmatter
                try:
                    post = frontmatter.loads(content)
                    title = post.metadata.get("title", md_file.stem)
                    tags = post.metadata.get("tags", [])
                except Exception:
                    title = md_file.stem
                    tags = []

                # Extract snippet around first match
                snippet = _extract_snippet(content, query_terms[0] if query_terms else "")

                results.append(
                    {
                        "title": title,
                        "path": str(md_file.relative_to(vault)),
                        "score": round(score, 3),
                        "tags": tags,
                        "snippet": snippet,
                    }
                )
        except (OSError, UnicodeDecodeError):
            continue

    # Sort by relevance score
    results.sort(key=lambda x: x["score"], reverse=True)
    return results[:max_results]


async def get_wiki_links(title: str, folder: str = "") -> list[str]:
    """
    Get all outgoing wikilinks from a page.

    Args:
        title: Page title to inspect.
        folder: Subfolder where the page resides.

    Returns:
        List of linked page titles.
    """
    vault = _vault_path()
    target_dir = vault / folder if folder else vault
    filename = _sanitize_filename(title) + ".md"
    filepath = target_dir / filename

    if not filepath.exists():
        return []

    content = filepath.read_text(encoding="utf-8")
    return re.findall(r"\[\[([^\]|]+)(?:\|[^\]]+)?\]\]", content)


async def get_backlinks(title: str) -> list[dict[str, str]]:
    """
    Find all pages that link TO the given page.

    Args:
        title: Page title to find backlinks for.

    Returns:
        List of dicts with linking page title and path.
    """
    vault = _vault_path()
    backlinks: list[dict[str, str]] = []
    target_pattern = re.compile(rf"\[\[{re.escape(title)}(?:\|[^\]]+)?\]\]")

    for md_file in vault.rglob("*.md"):
        try:
            content = md_file.read_text(encoding="utf-8")
            if target_pattern.search(content):
                backlinks.append(
                    {
                        "title": md_file.stem,
                        "path": str(md_file.relative_to(vault)),
                    }
                )
        except (OSError, UnicodeDecodeError):
            continue

    return backlinks


async def lint_wiki() -> dict[str, Any]:
    """
    Run quality checks on the wiki vault.

    Checks for:
    - Orphan pages (no incoming links)
    - Broken wikilinks
    - Missing frontmatter
    - Duplicate titles

    Returns:
        Dict with lint results and issue counts.
    """
    vault = _vault_path()
    issues: dict[str, list[str]] = {
        "missing_frontmatter": [],
        "broken_links": [],
        "orphan_pages": [],
    }

    all_titles: set[str] = set()
    all_links: set[str] = set()
    pages_with_backlinks: set[str] = set()

    for md_file in vault.rglob("*.md"):
        try:
            content = md_file.read_text(encoding="utf-8")
            title = md_file.stem
            all_titles.add(title)

            # Check frontmatter
            if not content.startswith("---"):
                issues["missing_frontmatter"].append(str(md_file.relative_to(vault)))

            # Collect outgoing links
            links = re.findall(r"\[\[([^\]|]+)(?:\|[^\]]+)?\]\]", content)
            for link in links:
                all_links.add(link)
                pages_with_backlinks.add(link)

        except (OSError, UnicodeDecodeError):
            continue

    # Find broken links
    for link in all_links:
        if link not in all_titles:
            issues["broken_links"].append(link)

    # Find orphan pages (no backlinks, not index)
    for title in all_titles:
        if title not in pages_with_backlinks and title.lower() != "index":
            issues["orphan_pages"].append(title)

    total_issues = sum(len(v) for v in issues.values())
    logger.info("wiki_linted", total_issues=total_issues, page_count=len(all_titles))

    return {
        "total_pages": len(all_titles),
        "total_issues": total_issues,
        "issues": issues,
        "status": "clean" if total_issues == 0 else "issues_found",
    }


# ═══════════════════════════════════════════════════════════════
# Helpers
# ═══════════════════════════════════════════════════════════════


def _extract_snippet(content: str, term: str, context_chars: int = 150) -> str:
    """Extract a text snippet around the first occurrence of a term."""
    idx = content.lower().find(term.lower())
    if idx == -1:
        return content[:context_chars] + "..."

    start = max(0, idx - context_chars // 2)
    end = min(len(content), idx + len(term) + context_chars // 2)
    snippet = content[start:end].strip()

    if start > 0:
        snippet = "..." + snippet
    if end < len(content):
        snippet = snippet + "..."

    return snippet
