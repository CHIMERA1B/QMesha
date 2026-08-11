---
title: Obsidian Wiki
created: 2025-01-18T09:00:00Z
tags:
  - knowledge
  - wiki
  - memory
source: internal
---

# Obsidian Wiki

The Obsidian Wiki serves as QMesha's **persistent memory layer** — a living knowledge graph that agents read from and write to during every operation.

## Architecture

The wiki uses a hybrid memory backend:
1. **Obsidian Markdown** — Human-readable pages with YAML frontmatter
2. **ChromaDB Vectors** — Semantic search across all page content
3. **NetworkX Graph** — Wikilink relationship traversal

## Folder Structure

| Folder | Purpose |
|--------|---------|
| `Knowledge/` | Core concepts, architecture docs, reference material |
| `Councils/` | Council deliberation records and decisions |
| `Experiments/` | AutoResearch experiment logs and findings |
| `Deals/` | VC deal memos and evaluation records |
| `Self_Improvement/` | Self-optimization proposals and results |
| `Templates/` | Page templates for consistent structure |
| `Daily/` | Daily operation summaries |

## Wikilinks

Pages are connected via `[[wikilinks]]`:
- Forward links indicate dependencies or references
- Backlinks reveal which pages reference the current page
- Orphan detection identifies disconnected knowledge

## Related

- [[QMesha Architecture]]
- [[AutoResearch Loop]]
- [[Orchestrator]]
