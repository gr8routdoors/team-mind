# SPEC-002: Plugin Data Schema & Record Type System — Design

> **Since SPEC-013,** everything is stored and found through an interface. The storage calls and classes named here are those of the time. SPEC-013 lists [what each of them became](../SPEC-013-storage-interface/design.md#what-each-of-the-earlier-calls-became).

## Overview

This spec introduces a **record type** layer (renamed from doctype in SPEC-009) into Team Mind's plugin architecture. Record types are plugin-scoped document type declarations that serve as data contracts between plugins. Each plugin declares what types of documents it produces and what schema those documents follow. This enables cross-plugin data discovery, scoped queries, and a self-describing knowledge base that AI agents can introspect at runtime.

## Components

| Component | Type | Change |
|-----------|------|--------|
| RecordTypeSpec | Data Model | **New** — Dataclass representing a document type declaration (name, description, schema). |
| ToolProvider / IngestProcessor | Plugin Interface | **Extended** — Optional `record_types` property for plugins to declare their document types. |
| StorageAdapter | Abstraction | **Extended** — `plugin` and `record_type` columns, scoped query methods accepting filter lists. |
| PluginRegistry | Core Manager | **Extended** — Record type catalog methods for discovery across all registered plugins. |
| RecordTypeDiscoveryPlugin | Plugin | **New** — ToolProvider that exposes `list_record_types` as an MCP tool. |
| MarkdownPlugin | Plugin | **Migrated** — Declares the `markdown_source` and `markdown_chunk` record types, passes plugin/record type on save. |

## Data Model

### RecordTypeSpec

```python
@dataclass
class RecordTypeSpec:
    name: str                                  # e.g., "markdown_chunk", "user_interest"
    description: str                           # Human-readable purpose
    schema: dict = field(default_factory=dict) # JSON Schema of the metadata, with "type": "object"
    plugin: str = ""                           # Owning plugin name (set automatically on registration)
    decay_half_life_days: float | None = None  # None = no decay (SPEC-004)
    default_reliability: float | None = None   # 0.0 to 1.0, the starting score (SPEC-007)
    submittable: bool = False                  # Callers can send such records in (SPEC-012)
    embed_source: list[str] | None = None      # Payload fields whose text is embedded (SPEC-012)
```

Since SPEC-012, the schema is mandatory: registration refuses a record type without a valid one, and `write_record` refuses a payload that doesn't fit it.

**Fully-qualified record type name:** `{plugin}:{record_type}` — e.g., `markdown_plugin:markdown_chunk`.

### Storage Schema

```sql
CREATE TABLE documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uri TEXT NOT NULL,
    plugin TEXT NOT NULL DEFAULT '',        -- owning plugin name
    record_type TEXT NOT NULL DEFAULT '',   -- document type within that plugin
    metadata JSON,
    content_hash TEXT,                      -- SPEC-005
    plugin_version TEXT DEFAULT '0.0.0',    -- SPEC-005
    semantic_type TEXT NOT NULL DEFAULT '', -- SPEC-008
    media_type TEXT NOT NULL DEFAULT '',    -- SPEC-008
    parent_id INTEGER REFERENCES documents(id) -- SPEC-011
);

CREATE INDEX idx_documents_plugin ON documents(plugin);
CREATE INDEX idx_documents_record_type ON documents(record_type);
CREATE INDEX idx_documents_plugin_record_type ON documents(plugin, record_type);
CREATE INDEX idx_documents_uri_plugin_record_type ON documents(uri, plugin, record_type);
CREATE INDEX idx_documents_semantic_type ON documents(semantic_type);
CREATE INDEX idx_documents_parent_id ON documents(parent_id);
```

## Data Flow

### Ingestion (with record types)
1. Plugin receives a bundle via `process_bundle()`.
2. Plugin processes content and calls `write_record(storage, record_type, payload, uri, spec=...)`, which checks the payload and calls `storage.save_payload` for a new record with a vector (since SPEC-012).
3. StorageAdapter writes the row with explicit `plugin` and `record_type` columns.

### Cross-plugin query
1. A ToolProvider plugin (e.g., TripPlanner) wants user interests.
2. It calls `storage.retrieve_by_vector_similarity(vector, record_types=["user_interest"], plugins=["travel_preferences"])`.
3. StorageAdapter applies `WHERE plugin IN (...) AND record_type IN (...)` filters before the KNN search, so only matching records are candidates.
4. Results come back scoped to the requested data.

### Discovery
1. AI client calls `list_record_types` MCP tool (optionally filtered by `plugins` and/or `record_types` lists).
2. RecordTypeDiscoveryPlugin reads the PluginRegistry's record type catalog and applies the filters.
3. Returns a flat list of the matching record types with their schemas, in the order of registration.

### Scoped semantic search
1. AI client calls `semantic_search(query, plugins=["travel_preferences"], record_types=["user_interest"])`.
2. MarkdownPlugin passes the filter lists through to `StorageAdapter.retrieve_by_vector_similarity` for each tenant that is searched.
3. Results come back scoped to the intersection of the filters.

## API Contracts

### StorageAdapter (extended)

```python
def save_payload(
    self, uri: str, metadata: dict, vector: list[float],
    plugin: str, record_type: str,
    # Optional fields of the row follow: see src/team_mind_mcp/storage/sqlite/adapter.py
) -> int:

def retrieve_by_vector_similarity(
    self, target_vector: list[float], limit: int = 5,
    plugins: list[str] | None = None,
    record_types: list[str] | None = None,
    metadata_filters: dict[str, str | float | bool] | None = None  # SPEC-010
) -> list[dict]:
```

### PluginRegistry (extended)

```python
def get_record_type_catalog(self) -> list[RecordTypeSpec]:
    """All record types across all registered plugins."""

def get_record_types_for_plugin(self, plugin_name: str) -> list[RecordTypeSpec]:
    """What record types does a specific plugin declare?"""

def get_plugins_for_record_type(self, record_type: str) -> list[str]:
    """Which plugins produce a given record type?"""
```

### MCP Tools

```
list_record_types(plugins?: list[str], record_types?: list[str]) -> list[{plugin, name, description, schema, submittable}]

semantic_search(query?: str, limit?: int, plugins?: list[str], record_types?: list[str],
                metadata_filters?: dict, tenant_ids?: list[str]) -> list[SearchResult]
```

**Design principle:** Every surface that accepts a plugin or record type filter accepts a list. Single-value is just a list of one. This applies to the StorageAdapter searches and the MCP tools alike.

## Trade-offs & Decisions

| Decision | Options Considered | Rationale |
|----------|-------------------|-----------|
| Optional `record_types` property | Required vs optional on interfaces | Backward-compatible — plugins that don't declare record types still work. The property defaults to an empty list. |
| `save_payload` signature change | New method vs extend existing | Extending the existing method (with `plugin`/`record_type` params) keeps one code path. Existing callers must be updated, which is acceptable given the small surface area. |

## Execution Plan

### Task 1: RecordTypeSpec Model
- Define the `RecordTypeSpec` dataclass.
- Add optional `record_types` property to `ToolProvider` and `IngestProcessor` base classes.
- *Stories:* STORY-001

### Task 2: Storage Schema Evolution
- Add `plugin` and `record_type` columns to `documents` table.
- Add indexes for efficient filtering.
- Update `save_payload` signature.
- *Stories:* STORY-002

### Task 3: Scoped Queries
- Extend `retrieve_by_vector_similarity` to accept optional `plugins` and `record_types` filter lists.
- Build SQL dynamically with `IN` clauses when filters are provided.
- *Stories:* STORY-003

### Task 4: Record Type Registry
- Add catalog methods to `PluginRegistry`.
- Collect record types from plugins on registration.
- *Stories:* STORY-004

### Task 5: Discovery MCP Tool
- Build `RecordTypeDiscoveryPlugin` as a ToolProvider.
- Expose `list_record_types` tool.
- *Stories:* STORY-005

### Task 6: Migrate Existing Plugins
- Update `MarkdownPlugin` to declare a `markdown_chunk` record type and pass plugin/record type on save.
- Update any other plugins that write to storage.
- *Stories:* STORY-006
