# SPEC-002: Plugin Data Schema & Record Type System

> **Since SPEC-013,** everything is stored and found through an interface. The storage calls and classes named here are those of the time. SPEC-013 lists [what each of them became](../SPEC-013-storage-interface/design.md#what-each-of-the-earlier-calls-became).

## Overview

The Plugin Data Schema spec introduces a formal **record type** system (renamed from doctype in SPEC-009) that lets plugins declare the types of documents they produce, complete with schemas. This enables cross-plugin data discovery and querying while maintaining strict plugin ownership of data. Record types are plugin-scoped (namespaced as `plugin_name:record_type_name`) to prevent collisions at scale.

## Scope

**In scope:**
- `RecordTypeSpec` model for declaring document types with schemas.
- `record_types` property on plugin interfaces (opt-in).
- Storage schema evolution: `plugin` and `record_type` as first-class indexed columns on the `documents` table.
- Scoped query methods on `StorageAdapter` — filter by plugin(s) and/or record type(s).
- Record type catalog on `PluginRegistry` for runtime discovery.
- MCP tool (`list_record_types`) exposing the catalog to connected AI clients.
- Migration of existing plugins (MarkdownPlugin, etc.) to declare record types.

**Out of scope:**
- Schema enforcement/validation on write (added by SPEC-012).
- Cross-instance record type federation.
- Record type versioning or evolution strategy.
- Access control (RBAC) on record type queries.

## Context

**References:**
- `agent-os/specs/SPEC-001-core-engine/` — Establishes the plugin system, StorageAdapter, and MCP gateway this spec extends.
- `agent-os/context/architecture/system-overview.md` — Plugin architecture and ingestion pipeline.
- `agent-os/product/mission.md` — Token-optimized precision retrieval philosophy.

**Standards:**
- Python code conventions per `agent-os/standards/code-style/python.md`.
- BDD acceptance criteria with inline pytest.

## Decisions

| Decision | Options Considered | Rationale |
|----------|-------------------|-----------|
| Plugin-scoped record types | Global shared names vs plugin-scoped namespacing | If you're querying another plugin's data, you already know it exists. Namespacing (`plugin:record_type`) eliminates collision risk at scale without losing discoverability. Only a `submittable` name (SPEC-012) has to be unique across plugins. |
| Enforced schemas (since SPEC-012) | Enforce on write vs advisory-only | Every record type must declare a JSON Schema, and `write_record` refuses a payload that doesn't fit it. Consumers can rely on the shape, and garbage stays out. |
| Multi-value query filters | Single plugin/record type vs list filters | `IN` clauses on indexed columns are efficient in SQLite. Letting callers pass lists avoids N separate queries and N KNN searches. |
| Shared documents table | Separate tables per plugin vs shared table with columns | A shared table with indexed `plugin`/`record_type` columns enables cross-plugin queries naturally. Separate tables would require UNION queries and complicate the storage API. |

## Stories

See `stories.yml` for current status.

| ID | Story | Status |
|----|-------|--------|
| STORY-001 | Record Type Specification Model | passing |
| STORY-002 | Storage Schema Evolution | passing |
| STORY-003 | Scoped Storage Queries | passing |
| STORY-004 | Record Type Registry & Catalog | passing |
| STORY-005 | Record Type Discovery MCP Tool | passing |
| STORY-006 | Migrate Existing Plugins to Record Types | passing |
