# SPEC-001: Core Information Architecture (MVP)

## Overview

The Core Information Architecture establishes the foundational "Team Mind" knowledge base. It builds an extensible MCP Server gateway, a resource bundle ingestion pipeline, an embedded SQLite storage abstraction for vectors and documents, and a foundational Markdown plugin that powers semantic search and full-document context retrieval for AI tooling.

## Scope

**In scope:**
- Base Python MCP Server allowing client connections.
- Plugin registration and tool-routing system.
- Bundle-based ingestion pipeline that hands the URIs to the enabled processors.
- Abstract storage layer backed natively by SQLite (with `sqlite-vec` + JSON).
- A basic Markdown semantic plugin that provides fast vector search.
- A dedicated Document Retrieval plugin that fetches the content behind Pointers (URIs), live or from the stored copy.

**Out of scope:**
- The Librarian validation pipeline (retired in ADR-006; SPEC-007 seeds reliability scores instead).
- Native MS Teams / Chat integrations (reserved for future specs).
- Complex domain plugins like AST parsers or Metric aggregators.
- Enterprise MongoDB migration.

## Context

**References:**
- `agent-os/context/architecture/system-overview.md` — Explains the ingestion pipeline and pluggable model.
- `agent-os/product/mission.md` — The guiding philosophy of token-optimized, precision retrieval.

**Standards:**
- Python code conventions (to be established/injected).
- Testing — TDD principles with BDD acceptance criteria.

**Visuals:**
- None for this core backend spec.

## Decisions

| Decision | Options Considered | Rationale |
|----------|-------------------|-----------|
| Embedded SQLite | SQLite vs Flat Files vs MongoDB | Zero-deployment friction for MVP, yet full support for vectors `sqlite-vec` and JSON document storage, avoiding flat-file brittleness. |
| Dedicated Retrieval Plugin | Unified vs Dedicated Plugin | Separating vector search (MarkdownPlugin) from content fetching (DocumentRetrievalPlugin) ensures we can cleanly handle URIs/Pointers without bloating domain-specific parsing plugins. |

## Stories

See `stories.yml` for current status.

| ID | Story | Status |
|----|-------|--------|
| STORY-000 | Executable Packaging & Delivery | passing |
| STORY-001 | MCP Gateway & Plugin Registry | passing |
| STORY-002 | SQLite Embedded Storage Engine | passing |
| STORY-003 | URI-based Bundle Ingestion Loop | passing |
| STORY-004 | Markdown Vector Plugin | passing |
| STORY-005 | Document Retrieval Plugin | passing |
| STORY-006 | CLI Configuration & Environment Variables | passing |
| STORY-007 | Bulk CLI Ingestion Subcommand | passing |
| STORY-008 | Live MCP Ingestion Tool | passing |
| STORY-009 | Decouple Plugin Interfaces | passing |
