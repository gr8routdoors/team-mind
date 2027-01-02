# SPEC-001: Core Information Architecture (MVP) — Design

> **Since SPEC-013,** everything is stored and found through an interface. The storage calls and classes named here are those of the time. SPEC-013 lists [what each of them became](../SPEC-013-storage-interface/design.md#what-each-of-the-earlier-calls-became).

## Overview

This MVP establishes the "Core Engine" backend in Python. It centers around a pluggable architecture where the MCP server handles external connectivity, the Ingestion Engine hands files/urls to the plugins as "Bundles", the Storage Layer manages SQLite connections, and individual Plugins register specialized tools and handle domain-specific data extraction.

## Components

| Component | Type | Purpose |
|-----------|------|---------|
| MCPGateway | Server Interface | Normalizes tools and handles AI client connections via the MCP Protocol. |
| PluginRegistry | Core Manager | Registers plugins, finds the plugin for each tool call, and names the processors enabled for the semantic types of an ingestion (since SPEC-008). |
| StorageAdapter | Abstraction | Manages one connection to a SQLite database and its schema (`sqlite-vec` + JSON1). Each tenant has its own (since SPEC-010). |
| IngestionPipeline | Event Loop | Runs when `ingest()` is called. Packages the URIs as Bundles and hands them to the enabled processors. |
| find_sources | Function | Expands folders into file URIs, and checks the scheme and path of each URI. Plugins read the content with `read_source`. |
| MarkdownPlugin | Plugin | Parses Markdown and plain text, generates embeddings with a local model (all-mpnet-base-v2), stores the Source Pointer, and registers `semantic_search`. |
| DocumentRetrievalPlugin | Plugin | Dedicated to fetching full source context from either the DB or the live URI pointer. Registers `get_full_document`, `get_document_segments` and `retrieve_documents`. |

## Data Flow

### Ingestion Flow
1. User or script submits a list of one or more URIs (file paths, web URLs, etc.).
2. `IngestionPipeline` uses `find_sources` to expand folders and check the URIs. One that can't be used is listed in `failures`, and the others go on.
3. `IngestionPipeline` asks the `PluginRegistry` which processors (e.g., `MarkdownPlugin`) are enabled for the semantic types.
4. `IngestionPipeline` creates an `IngestionBundle` for each of them, with only the URIs whose media type it takes, and calls its `.process_bundle(bundle)`.
5. `MarkdownPlugin` uses `read_source` to fetch the text of each URI, and splits it into paragraphs at the blank lines.
6. `MarkdownPlugin` stores the Source Pointer (URI) with `save_parent`, and each paragraph and its vector with `write_record`. Both write through the `StorageAdapter`.

### Retrieval Flow
1. AI Client calls `mcp_call("semantic_search", {"query": "how do I configure AWS"})`.
2. `MCPGateway` routes the tool call down to the registered `MarkdownPlugin`.
3. `MarkdownPlugin` vectorizes the query and calls `StorageAdapter` to perform a KNN query in the SQLite database of each tenant.
4. `MarkdownPlugin` returns the paragraphs it found, as stored, with their associated URIs to the AI Client.
5. AI Client determines it needs the full context, so it calls `mcp_call("get_full_document", {"uri": "file:///path/to/docs.md"})`.
6. `MCPGateway` routes to `DocumentRetrievalPlugin`, which answers only for a URI that something is stored under. It reads a file or web page that was ingested by reference live from its URI. Anything else comes from the DB: text that was sent in, a text that the plugin kept, and records that callers submitted.

## API Contracts

**MCP Tools (Exposed by MarkdownPlugin):**
- `semantic_search(query?: str, limit: int = 5, plugins?, record_types?, metadata_filters?, tenant_ids?) -> List[SearchResult]`. Without a query, it ranks the records by their score.

**MCP Tools (Exposed by DocumentRetrievalPlugin):**
- `get_full_document(uri: str, tenant_id: str = "default") -> List[str]`, one text for each thing stored under the URI.
- `get_document_segments` and `retrieve_documents`: see `src/team_mind_mcp/retrieval.py`.

## Trade-offs & Decisions

| Decision | Options Considered | Rationale |
|----------|-------------------|-----------|
| Deferring "Librarian" | Build now vs Phase 2 | Ensure the base deterministic SQLite, Vector, and MCP loop works perfectly before mixing in non-deterministic LLM-as-a-judge validation logic. |

---

## Execution Plan

Implementation tasks in recommended order:

### Task 1: Setup Storage Layer
- Scaffold SQLite connection management.
- Ensure extensions (`sqlite-vec`, JSON capability) function correctly.
- *Stories:* STORY-002

### Task 2: Core MCP Gateway & Extensibility
- Build Plugin interface/contract.
- Scaffold the `mcp` Python server and expose registered dummy tools.
- *Stories:* STORY-001

### Task 3: Bundle Broadcast Ingestion
- Implement the loop that accepts paths, creates Bundles, and alerts Plugins.
- *Stories:* STORY-003

### Task 4: Markdown Vector Plugin
- Implement Markdown parsing and embedding generation.
- Hook into Storage Adapter for saving vectors and pointers.
- Expose the semantic search tool.
- *Stories:* STORY-004

### Task 5: Document Retrieval Plugin
- Implement the dedicated retrieval plugin.
- Set up fetching from DB vs local file vs network URI.
- Expose the full document fetch tool.
- *Stories:* STORY-005
