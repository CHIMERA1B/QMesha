"""
Obsidian Memory Backend — Hybrid vector + graph memory system.

Combines:
- ChromaDB vector store for semantic similarity search
- NetworkX graph for relationship traversal
- Obsidian Wiki for human-readable persistent storage

This implements the Karpathy LLM Wiki pattern: agents write structured
knowledge that accumulates over time, forming a growing knowledge graph
that improves agent performance through retrieval.
"""

from __future__ import annotations

import contextlib
import hashlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import networkx as nx
import structlog

from qmesha.config import settings
from qmesha.tools.obsidian_wiki_tools import (
    create_wiki_page,
    query_wiki_graph,
)

logger = structlog.get_logger(__name__)


class ObsidianMemoryBackend:
    """
    Hybrid memory backend combining vector search, graph traversal,
    and Obsidian Wiki persistent storage.

    Usage:
        memory = ObsidianMemoryBackend()
        await memory.initialize()
        await memory.store("key_concept", content, metadata)
        results = await memory.recall("related query", top_k=5)
    """

    def __init__(self) -> None:
        self._graph = nx.DiGraph()
        self._vector_store: Any | None = None
        self._initialized = False
        self._collection_name = settings.chroma_collection

    async def initialize(self) -> None:
        """Initialize the memory backend components."""
        if self._initialized:
            return

        # Initialize ChromaDB vector store
        try:
            import chromadb

            client = chromadb.PersistentClient(path=settings.chroma_persist_dir)
            self._vector_store = client.get_or_create_collection(
                name=self._collection_name,
                metadata={"hnsw:space": "cosine"},
            )
            logger.info("vector_store_initialized", collection=self._collection_name)
        except Exception as e:
            logger.warning("vector_store_init_failed", error=str(e))
            self._vector_store = None

        # Build graph from existing wiki
        await self._build_graph_from_wiki()
        self._initialized = True
        logger.info(
            "memory_backend_initialized",
            graph_nodes=self._graph.number_of_nodes(),
            graph_edges=self._graph.number_of_edges(),
        )

    async def store(
        self,
        key: str,
        content: str,
        metadata: dict[str, Any] | None = None,
        folder: str = "",
        tags: list[str] | None = None,
        links: list[str] | None = None,
    ) -> dict[str, Any]:
        """
        Store a memory item across all backends.

        Args:
            key: Unique key/title for the memory.
            content: The content to store.
            metadata: Optional metadata dict.
            folder: Wiki folder to store in.
            tags: Tags for categorization.
            links: Related items to link to.

        Returns:
            Storage confirmation with IDs.
        """
        await self.initialize()

        # 1. Store in Obsidian Wiki
        wiki_result = await create_wiki_page(
            title=key,
            content=content,
            folder=folder,
            tags=tags,
            links=links,
            metadata=metadata,
        )

        # 2. Store in vector store
        doc_id = hashlib.sha256(key.encode()).hexdigest()[:16]
        if self._vector_store is not None:
            try:
                self._vector_store.upsert(
                    ids=[doc_id],
                    documents=[content],
                    metadatas=[
                        {
                            "key": key,
                            "folder": folder,
                            "tags": ",".join(tags or []),
                            "timestamp": datetime.now(UTC).isoformat(),
                            **(metadata or {}),
                        }
                    ],
                )
            except Exception as e:
                logger.warning("vector_store_upsert_failed", error=str(e))

        # 3. Update graph
        self._graph.add_node(key, content_hash=doc_id, folder=folder)
        if links:
            for link in links:
                self._graph.add_edge(key, link, relation="links_to")

        logger.info("memory_stored", key=key, folder=folder)

        return {
            "key": key,
            "doc_id": doc_id,
            "wiki_path": wiki_result.get("path"),
            "graph_node": True,
            "vector_stored": self._vector_store is not None,
        }

    async def recall(
        self,
        query: str,
        top_k: int = 5,
        strategy: str = "hybrid",
        folder_filter: str | None = None,
    ) -> list[dict[str, Any]]:
        """
        Recall memories relevant to a query.

        Strategies:
        - "vector": Pure semantic similarity search
        - "graph": Graph traversal from nearest node
        - "hybrid": Combined vector + graph (default)

        Args:
            query: The recall query.
            top_k: Number of results to return.
            strategy: Recall strategy to use.
            folder_filter: Optional folder filter.

        Returns:
            List of relevant memory items.
        """
        await self.initialize()

        results: list[dict[str, Any]] = []

        if strategy in ("vector", "hybrid"):
            vector_results = await self._vector_recall(query, top_k, folder_filter)
            results.extend(vector_results)

        if strategy in ("graph", "hybrid"):
            graph_results = await self._graph_recall(query, top_k)
            results.extend(graph_results)

        # Also search the wiki directly
        wiki_results = await query_wiki_graph(
            query=query,
            max_results=top_k,
            folder_filter=folder_filter,
        )
        for wr in wiki_results:
            results.append(
                {
                    "key": wr["title"],
                    "content": wr.get("snippet", ""),
                    "score": wr.get("score", 0),
                    "source": "wiki",
                    "path": wr.get("path"),
                }
            )

        # Deduplicate by key
        seen_keys: set[str] = set()
        unique_results: list[dict[str, Any]] = []
        for r in sorted(results, key=lambda x: x.get("score", 0), reverse=True):
            key = r.get("key", r.get("content", "")[:50])
            if key not in seen_keys:
                seen_keys.add(key)
                unique_results.append(r)

        return unique_results[:top_k]

    async def get_related(self, key: str, depth: int = 2) -> list[dict[str, Any]]:
        """
        Get related memories via graph traversal.

        Args:
            key: Starting node key.
            depth: How many hops to traverse.

        Returns:
            List of related memory items.
        """
        await self.initialize()

        if key not in self._graph:
            return []

        related: list[dict[str, Any]] = []
        visited: set[str] = {key}
        frontier: list[tuple[str, int]] = [(key, 0)]

        while frontier:
            current, current_depth = frontier.pop(0)
            if current_depth >= depth:
                continue

            for neighbor in self._graph.neighbors(current):
                if neighbor not in visited:
                    visited.add(neighbor)
                    edge_data = self._graph.edges[current, neighbor]
                    related.append(
                        {
                            "key": neighbor,
                            "relation": edge_data.get("relation", "linked"),
                            "depth": current_depth + 1,
                            "source": "graph",
                        }
                    )
                    frontier.append((neighbor, current_depth + 1))

        return related

    async def get_stats(self) -> dict[str, Any]:
        """Get memory backend statistics."""
        await self.initialize()

        vector_count = 0
        if self._vector_store is not None:
            # Statistics are diagnostic, so a store that cannot report a count
            # should degrade this figure rather than fail the whole call.
            with contextlib.suppress(Exception):
                vector_count = self._vector_store.count()

        return {
            "graph_nodes": self._graph.number_of_nodes(),
            "graph_edges": self._graph.number_of_edges(),
            "vector_documents": vector_count,
            "initialized": self._initialized,
            "collection": self._collection_name,
        }

    # ═══════════════════════════════════════════════════════════
    # Internal Methods
    # ═══════════════════════════════════════════════════════════

    async def _build_graph_from_wiki(self) -> None:
        """Build the in-memory graph from existing wiki pages."""
        vault = Path(settings.obsidian_vault_path)
        if not vault.exists():
            return

        for md_file in vault.rglob("*.md"):
            title = md_file.stem
            self._graph.add_node(title, path=str(md_file))

            # Parse wikilinks
            try:
                import re

                content = md_file.read_text(encoding="utf-8")
                links = re.findall(r"\[\[([^\]|]+)(?:\|[^\]]+)?\]\]", content)
                for link in links:
                    self._graph.add_edge(title, link, relation="links_to")
            except (OSError, UnicodeDecodeError):
                continue

    async def _vector_recall(
        self,
        query: str,
        top_k: int,
        folder_filter: str | None = None,
    ) -> list[dict[str, Any]]:
        """Recall from vector store."""
        if self._vector_store is None:
            return []

        try:
            where_filter = None
            if folder_filter:
                where_filter = {"folder": folder_filter}

            results = self._vector_store.query(
                query_texts=[query],
                n_results=top_k,
                where=where_filter,
            )

            items: list[dict[str, Any]] = []
            if results and results["documents"]:
                for i, doc in enumerate(results["documents"][0]):
                    meta = results["metadatas"][0][i] if results["metadatas"] else {}
                    distance = results["distances"][0][i] if results["distances"] else 1.0
                    items.append(
                        {
                            "key": meta.get("key", f"doc_{i}"),
                            "content": doc,
                            "score": 1.0 - distance,  # Convert distance to similarity
                            "source": "vector",
                            "metadata": meta,
                        }
                    )
            return items
        except Exception as e:
            logger.warning("vector_recall_failed", error=str(e))
            return []

    async def _graph_recall(self, query: str, top_k: int) -> list[dict[str, Any]]:
        """Recall from graph by finding nodes with matching names."""
        results: list[dict[str, Any]] = []
        query_terms = query.lower().split()

        for node in self._graph.nodes:
            node_lower = node.lower()
            score = sum(1 for term in query_terms if term in node_lower)
            if score > 0:
                results.append(
                    {
                        "key": node,
                        "score": score / len(query_terms),
                        "source": "graph",
                        "connections": list(self._graph.neighbors(node))[:5],
                    }
                )

        results.sort(key=lambda x: x["score"], reverse=True)
        return results[:top_k]
