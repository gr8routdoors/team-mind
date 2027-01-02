# ADR-001: Plugin-Scoped Record Types as Cross-Plugin Data Contracts

**Status:** Accepted (terminology updated: `doctype` → `record_type` per SPEC-009)
**Date:** 2026-03-25
**Superseded in part by:** [ADR-011: Structured Ingestion Contracts](ADR-011-structured-ingestion-contracts.md). Schemas are now mandatory and enforced on every write, so Decision 6 (advisory schemas), rejected Alternative 3, and "Advisory schemas may mislead" no longer hold. A `submittable` record type name must also be unique across plugins.
**Spec:** SPEC-002 (Plugin Data Schema & Record Type System)
**See also:** [Plugin Developer Guide](../plugin-developer-guide.md) — practical guide for building plugins

> **Since SPEC-013,** everything is stored and found through an interface. The storage calls and classes named here are those of the time. SPEC-013 lists [what each of them became](../../../specs/SPEC-013-storage-interface/design.md#what-each-of-the-earlier-calls-became).

## Context

Team Mind's plugin architecture (SPEC-001) established a system where plugins can ingest documents and expose MCP tools. However, the data model has no formal concept of document types. All documents go into a single `documents` table with a freeform `metadata` JSON blob — the only type signal is an ad-hoc `"plugin"` key buried in that JSON.

This creates three problems:

1. **No cross-plugin data access.** A tool-only plugin (e.g., a trip planner) cannot meaningfully query data produced by an ingestion plugin (e.g., travel preferences) because there's no way to scope queries to specific data types.

2. **No data discovery.** An AI agent connected to the MCP server has no way to ask "what kinds of data exist in this knowledge base?" — it can only do blind semantic searches.

3. **No data contracts.** Plugins that want to consume another plugin's data have no way to understand the shape of that data without reading the source code.

The immediate trigger was designing a travel agent plugin that needs to store user interests, destination profiles, and trip history as distinct document types — then have separate tool plugins query across those types.

## Decision

We introduce **record types** — plugin-scoped document type declarations that serve as data contracts between plugins.

### Core design:

1. **`RecordTypeSpec` dataclass** — Each plugin declares the document types it produces via a `record_types` property, including a name, description, and advisory JSON schema.

2. **Plugin-scoped namespacing** — Record types are namespaced as `{plugin}:{record_type}` (e.g., `markdown_plugin:markdown_chunk`). There are no global/shared record type names.

3. **First-class storage columns** — `plugin` and `record_type` become indexed columns on the `documents` table (promoted from buried-in-metadata to queryable columns).

4. **List-based filtering everywhere** — Every surface that accepts a plugin or record type filter accepts a `list[str]`. This applies from the store's searches to the MCP tools (`semantic_search`, `list_record_types`). The lookups on `PluginRegistry` are not filters, and take one name. Single-value filtering is just a list of one.

5. **Discovery MCP tool** — A `list_record_types` tool exposes the record type catalog to connected AI clients, enabling self-describing knowledge bases.

6. **Advisory schemas** — Record type schemas describe the expected shape of metadata but are not enforced on write. Enforcement is deferred to the Librarian pipeline (Phase 2).

## Alternatives Considered

### 1. Separate tables per plugin

Each plugin would own its own SQLite table(s).

**Rejected because:**
- Cross-plugin queries would require `UNION` across unknown table names.
- The StorageAdapter API would become plugin-aware (leaky abstraction).
- Adding a new plugin would mean DDL changes, not just data.

### 2. Global/shared record type names (no plugin namespacing)

Any plugin could emit documents with record type `"user_interest"` and consumers would query by record type alone.

**Rejected because:**
- At scale, uncoordinated teams would collide on names.
- If you're querying another plugin's data, you already know that plugin exists — so namespacing costs nothing.
- Plugin-scoped names make ownership unambiguous.

### 3. Enforced schemas on write

Validate metadata against the declared JSON schema before saving.

**Rejected for now because:**
- Adds rigidity during a phase where schemas are still evolving.
- The Librarian (Phase 2) is the natural place for validation — it already sits in the ingestion pipeline as a quality gate.
- Advisory schemas give consumers enough to work with without blocking producers.

### 4. Single-value filters on MCP tools (pass one plugin or record type)

MCP tools would accept a single string filter, not lists.

**Rejected because:**
- Forces N round-trips for N-value queries.
- Inconsistent with the StorageAdapter layer (which benefits from `IN` clauses).
- A list of one is a perfectly good single-value filter — no reason to have two APIs.

## Consequences

### Positive

- **Cross-plugin data access** becomes a first-class capability. Tool plugins can query by record type across all plugins without coupling to specific implementations.
- **Self-describing knowledge base.** AI agents can call `list_record_types` to discover what data exists and adapt their queries accordingly.
- **Clean ownership model.** Every document row has an explicit owner (`plugin` column). No ambiguity about who produced what.
- **Efficient queries.** Indexed `plugin`/`record_type` columns with `IN` clauses are fast in SQLite. Composite index on `(plugin, record_type)` covers the common combined filter case.
- **Backward compatible.** The `record_types` property is optional — existing plugins that don't declare record types continue to work.

### Negative

- **Breaking change to `save_payload`.** The signature gains required `plugin` and `record_type` parameters. All existing callers (MarkdownPlugin) must be updated. Mitigated by the small surface area (currently one plugin writes to storage).
- **Advisory schemas may mislead.** Consumers might assume metadata matches the declared schema when it doesn't. Mitigated by documenting schemas as advisory and planning enforcement for Phase 2.
- **Schema evolution not addressed.** If a plugin changes its record type schema across versions, existing documents don't match the new schema. Deferred — this is a versioning problem for a future ADR.

### Neutral

- No migration needed for existing databases in production — there are none yet (pre-release).
- The `RecordTypeDiscoveryPlugin` adds one more plugin to the registry, but it's lightweight (catalog lookup only, no storage).

## Implementation

See SPEC-002 for full stories and acceptance criteria. Key files affected:

| File | Change |
|------|--------|
| `plugins.py` | `RecordTypeSpec` dataclass, `record_types` property on base classes |
| `registry.py` | Catalog methods on `PluginRegistry` |
| `storage/` | `plugin`/`record_type` columns, indexes, updated `save_payload` and `retrieve_by_vector_similarity` signatures |
| `markdown.py` | Declare `markdown_chunk` record type, pass plugin/record type on save, accept filters on `semantic_search` |
| New: `discovery.py` | `RecordTypeDiscoveryPlugin` exposing `list_record_types` MCP tool |
