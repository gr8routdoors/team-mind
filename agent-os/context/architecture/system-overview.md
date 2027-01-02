# System Architecture Overview

> **Building a plugin?** Start with the [Plugin Developer Guide](plugin-developer-guide.md) — it covers what you own, what the platform provides, and how to build with both storage modes.

## Design Philosophy

The core philosophy of "Team Mind" is to provide an intelligent, token-optimized, and highly extensible enterprise knowledge base. Moving beyond traditional "dumb" RAG (Retrieval-Augmented Generation) which relies solely on text chunking and semantic fuzziness, this system embraces a **Structured, Pluggable Architecture**. 

It prioritizes:
1. **Token Optimization & Precision:** Giving AI agents exactly the structural information they need (e.g., AST signatures) rather than raw, noisy files.
2. **Deterministic Retrieval:** Allowing agents to invoke explicit tools for specific data types instead of relying on unpredictable semantic search for everything.
3. **Rich, Multipronged Ingestion:** A single source file or resource can be processed by multiple specialized plugins to extract diverse layers of value (semantics, metrics, structural graphs).

## Project Structure & Architecture

The system is decomposed into three primary layers:

### 1. The Gateway Layer (MCP Server)
The universal entry point for the system is a **Model Context Protocol (MCP) Server**.
- It acts as the Host/Router that registers tools exposed by the underlying plugins.
- It normalizes the interface so that any MCP-compliant client (Claude, Cursor, custom agents) can seamlessly interact with the enterprise knowledge base.
- **Dynamic plugin management:** Plugins can be registered and unregistered at runtime via `register_plugin` / `unregister_plugin` MCP tools, without restarting the server. Core plugins (Markdown, Retrieval, etc.) are bundled; additional plugins are loaded dynamically from Python module paths and persisted across restarts.
- For non-MCP human interfaces (like MS Teams bots), a lightweight "Router API" (potentially backed by a fast LLM) will act as an intermediary client to query the MCP server on the human's behalf.

### 2. The Ingestion Pipeline (Semantic Routing & Validation)
Ingestion is treated as a systemic, multi-stage event rather than a simple database write.

There are **two entry points**, and both converge on one validated write path:

1. **Raw extract (`ingest_documents`)** — the caller hands the pipeline data to be refined. Data may be supplied **by reference** (a URI that the plugin fetches; the platform expands local paths and directories and passes on `file://`, `http://` and `https://` URIs) or, as of SPEC-012, **by value** (text supplied inline via a `documents` item carrying `{uri, content, media_type}` — no fetch). A routed `IngestProcessor` parses, chunks, embeds, and writes it.
2. **Validated structured push (`submit_structured`, SPEC-012)** — the caller (an AI agent in its own harness, or a deterministic tool) has *already refined* a record and pushes the finished instance of a declared `record_type` directly. There is nothing to parse; the framework validates the payload against the record type's JSON Schema at the boundary, writes it, and emits an event so observers react.

Both paths — and any plugin refining its own output — write through a **single canonical, self-validating method, `write_record`** (see [The Validated Write Path](#the-validated-write-path-spec-012) below, including its one exception). This is the platform's first schema enforcement: `RecordTypeSpec.schema` went from an advisory dict to a **mandatory JSON Schema enforced by `write_record` on every write**.

- **Resource Bundles & URIs:** The system abstracts incoming data as "Resources" identified by URIs (e.g., `file://`, `https://`), not just local files. By reference, only `file://`, `http://` and `https://` are accepted today; content supplied by value may use any scheme. A "Bundle" contains one or more of these Resources. A URI is always the **identity key** (idempotency / updates) even when the content is supplied by value with no fetchable location.
- **Dual-Mode Storage (Pointers + Embedded Content):** Each document row supports two retrieval modes. **Pointer mode:** the row stores a URI reference; when an AI requests the full document, a Resolver fetches it live from the source (`file://`, `https://`, etc.). This prevents data duplication at enterprise scale. **Embedded mode:** the full content is stored directly in the row's `metadata` JSON under `local_payload` (or `_sent_text`, for text that a caller sent in by value); retrieval is instantaneous with no external dependency. Plugins choose per-document which mode to use at ingestion time — both are first-class, and a single knowledge base freely mixes them. Embedded mode is essential for ephemeral content (uploaded text, chat transcripts, API responses) that has no stable external URI.
- **Local Search Model:** `team_mind_mcp.embedding` turns texts into vectors with all-mpnet-base-v2, which runs on the same computer in ONNX Runtime. Stored texts and queries go through the same function. SQLite's `user_version` in each tenant's file names the version of its vectors (`VECTORS_VERSION`). A search in a file with an older version is refused with the advice to run `team-mind-mcp reindex`, which makes the vectors again from the stored records.
- **Semantic Type Routing (SPEC-008):** Processors are no longer broadcast to unconditionally. The ingestion caller specifies `semantic_types` (e.g., `["architecture_docs"]`), and the pipeline routes the bundle only to `IngestProcessor` plugins registered for those types. Within a routed bundle, plugins additionally filter by their declared media type capabilities — a MarkdownPlugin only receives markdown and plain text (`.md`, `.txt`, or inline content declared as such) even when routing is via `["*"]`. See the [Three-Type Model](#three-type-model) section below.
- **Phase 1 — Processing:** When a Bundle is ingested, the pipeline routes it to matching `IngestProcessor` plugins in parallel. Each processor parses the bundle, extracts domain-specific value (e.g., parsing code ASTs, vectorizing text, extracting facts), writes to storage, and returns structured `IngestionEvent` objects describing what was written.
- **Phase 2 — Observation:** After all processors complete, the collected `IngestionEvent` objects are broadcast to all registered `IngestObserver` plugins. Observers react to completed ingestion — auditing, notifications, cross-plugin triggers — without processing raw URIs. Observers are guaranteed to see the final committed state. EventFilter now supports `semantic_types` filtering.
- **Reliability Seeding (SPEC-007 — implemented):** The original inline Librarian concept has been retired (ADR-006). Reliability is addressed via three-layer score seeding at ingestion time: (1) caller-supplied `reliability_hint` (passed through `ingest_documents`, `submit_structured`, or the `--reliability` CLI flag); (2) plugin-declared `RecordTypeSpec.default_reliability`; (3) platform default of `0.0`. The canonical `write_record` resolves this ladder and seeds `usage_score` in `doc_weights` — the same passthrough for both the raw and structured-push paths.
- **Future: Curator:** An asynchronous background process will scan for near-duplicate content across different URIs and cross-document contradictions (semantic deduplication + contradiction detection). *(Future — see ADR-006)*

#### The Validated Write Path (SPEC-012)

Every record — pushed externally via `submit_structured`, extracted by a processor on the raw path, or produced by a future meta-plugin — is written through **one** toolkit method, `write_record`. Making it the single choke point means schema validation is universal and free, and the external endpoint needs no validation logic of its own. The one exception is a SPEC-011 parent, which has no vector and no weight row: `store_sources`, the method that stores a source with its segments, checks its payload and stores it. The segments go through `write_record`. The store below `write_record` validates nothing, so a plugin that calls its `save` itself bypasses the check.

`write_record` owns, in order: **validate** the payload against the record type's JSON Schema (reject and write nothing on failure) → **embed** the text at the declared `embed_source` (or store no vector) → **content_hash** → **reliability ladder** (SPEC-007) → **idempotency** (insert vs. update-in-place, SPEC-005) → **store the payload 1:1 as `metadata`**.

Enforcement is **mandatory — no opt-out**: every `record_type` must declare a valid, non-empty JSON Schema for an object (registration rejects anything else), and the schema describes the `metadata` sub-document only (envelope fields such as `uri`, `plugin`, `content_hash` are rejected from a submittable schema). `submittable` is a separate axis controlling only external-push exposure, never whether validation runs. The `metadata` is stored **1:1 with the validated payload** (the pipeline adds only `_sent_text`, for text sent in by value) and stays nested (never flattened), which keeps a record type's JSON Schema translatable to MongoDB's `$jsonSchema` at scale (see ADR-011 §1 for what has to be translated). `submit_structured` is a batch endpoint — strict per record, best-effort across the batch, empty batch rejected — and reuses the existing Phase-2 observer broadcast, so observers subscribed by `record_type` fire on pushed records (which carry `semantic_types=[]`). See [ADR-011](ADRs/ADR-011-structured-ingestion-contracts.md).

### 3. The Plugin Architecture (Renderers/Processors)
Plugins are specialized engines that handle both the ingestion parsing of resources and the registration of retrieval tools to the MCP Server.
- **Built-in plugins, among others:**
  - *Markdown/Text Plugin:* Handles chunking and vector search. (Registers tool: `semantic_search`)
  - *Document Retrieval Plugin:* Dedicated plugin for fetching the full content of ingested documents, from local DB storage or from the live source they were ingested from. (Registers tools: `get_full_document`, `get_document_segments`, `retrieve_documents`)
- **Plugins that someone could write** (not included):
  - *AST/Code Plugin:* Parses code into structural relationships, with tools to look up a class signature or a method.
  - *Metrics Plugin:* Analyzes code churn or complexity during ingestion, with a tool to read a file's metrics.

## Three-Type Model

SPEC-008 (ADR-007) introduces three distinct type concepts for all data in the system:

| Type | What it answers | Set by | Example |
|------|----------------|--------|---------|
| **Semantic type** | "What does this data *mean*?" | Ingestion caller | `architecture_docs`, `payment_service` |
| **Media type** | "How is this data *encoded*?" | File extension, or the caller for text sent by value | `text/markdown`, `text/x-java` |
| **Record type** | "What did the plugin *produce*?" | Plugin, at write time | `markdown_chunk`, `code_signature` |

Record type replaced the earlier `doctype` field (renamed in SPEC-009).

### Activation Model

Registered plugins exist in one of two operational states:

- **Available:** Plugin is registered, its tools are active and discoverable — but it has no semantic type associations, so it receives no ingestion traffic.
- **Enabled:** Plugin has one or more semantic types configured (`["architecture_docs"]` or `["*"]` for wildcard). It processes ingestion bundles for those types, subject to its media type capabilities.

This model ensures that newly installed plugins don't silently process all content. Activation requires an explicit admin action — associating semantic types with the plugin at registration time. The built-in Markdown plugin is enabled with `["*"]` when there is no `~/.team-mind.toml`; otherwise that file decides, until the plugin is unregistered. When it is registered again, the types given there count.

## Multi-Tenancy & Metadata Search (SPEC-010)

### Tenant Sharding Architecture

Every document belongs to exactly one tenant. Tenancy is implemented at the **SQLite file level** — each tenant gets its own database file. This means KNN vector search operates on exactly the right dataset by construction, avoiding the selectivity problem that plagues column-based tenant filtering.

```mermaid
graph TD
    subgraph "~/.team-mind/"
        SYS[(system.sqlite<br/>registered_plugins<br/>tenants)]
        subgraph "tenants/"
            D[(default/data.sqlite<br/>documents<br/>vec_documents<br/>doc_weights<br/>feedback_log)]
            U1[(user-123/data.sqlite<br/>documents<br/>vec_documents<br/>doc_weights<br/>feedback_log)]
            U2[(user-456/data.sqlite<br/>documents<br/>vec_documents<br/>doc_weights<br/>feedback_log)]
        end
    end
```

**Key rules:**
- `system.sqlite` holds plugin registry (`registered_plugins`) and tenant directory (`tenants`). Plugins are global — registered once, available to all tenants.
- Each tenant's `data.sqlite` holds `documents`, `vec_documents`, `doc_weights`, and `feedback_log`. No `tenant_id` column — the file *is* the tenant scope.
- The default tenant `"default"` is auto-created on startup. Single-tenant deployments use it and never think about sharding.

### Storage

`Storage` is the interface to everything that is stored ([ADR-012](ADRs/ADR-012-storage-interface.md)). It keeps each tenant's records, and lists the tenants and the plugins that were added. Plugins and pipelines ask it for a tenant's records, a `RecordStore`, and never open a database themselves. `SqliteStorage` implements it, and only the command line names that class.

```mermaid
graph LR
    subgraph "Storage"
        CREATE[create_tenant]
        LIST[list_tenants]
        GET[records_of]
        PLUGINS[save_plugin<br/>enabled_plugins<br/>has_plugin<br/>disable_plugin]
    end

    Pipeline -->|tenant_id| GET
    MCPTools -->|tenant_id| GET
    MCPTools -->|tenant_ids| ASK[ask_tenants<br/>scatter-gather]
    ASK -->|each tenant_id| GET
    GET --> RS[RecordStore<br/>per-tenant data.sqlite]
    GET --> SYS[(system.sqlite)]
    CREATE --> SYS
    LIST --> SYS
    PLUGINS --> SYS
```

**How `SqliteStorage` does it:**
- `open()` opens `system.sqlite`, and makes its tables and the default tenant if they aren't there yet.
- `records_of(tenant_id)` opens the tenant's `data.sqlite`. At most 64 files stay open. The one that was used longest ago is closed to make room, and is opened again when its records are needed, so a caller can keep what `records_of` returned. It raises `TenantNotFoundError` for a tenant that isn't registered, and `InvalidTenantIdError` for an id that doesn't name a folder of its own.
- `create_tenant(tenant_id)` registers the tenant in `system.sqlite`; its directory is made on first access. Idempotent. Refuses an id that can't name a folder ([ADR-010](ADRs/ADR-010-tenant-sharding.md)).

`IngestionPipeline` creates a tenant that isn't registered when something is ingested for it.

**What every store promises,** so that one can take the place of another:
- Every call is awaited, and happens completely or not at all. No lock is held between two calls.
- What was saved comes back the same, up to 10 MB for each record.
- What was hidden, deleted or replaced never turns up in a search again. A new record may take a moment to turn up, and `wait_until_findable` waits for that. SQLite finds it at once.
- Ids are whole numbers, unique within a tenant and never used again. Their order means nothing.
- Errors are Team Mind's own (`storage/errors.py` and `tenant_ids.py`). A `StorageError` has that of the database as its cause.

**To add a store,** write a package next to `storage/sqlite/` that implements `Storage` and `RecordStore`, and name its class in `cli.py`. Then add a `StoreUnderTest` for it to `STORES` in `tests/stores.py`, and all of the tests in `tests/core/storage/` run on it too. `tests/core/test_store_boundary.py` makes sure that only the SQLite store, its tests and two helpers import `sqlite3`, and that in the source only `cli.py` names the store.

### Writing

- `save(record)` stores one record, in place of the one with its URI, plugin and record type. `write_record` ends in it.
- `find_source(key)` tells what is stored of a source, with a `Revision`. `replace_source(source, replacing=revision)` puts a new version in its place, with its segments, in one step, and hands on the feedback. If the source has changed since, it raises `SourceChangedError`. `store_sources` looks up, compares, reads, embeds and tries again around these two.
- `delete(key)` deletes what is stored under a key, with its segments.
- A text that was sent in goes along with these calls, as a `SentText`. `sent_texts.py` decides when, through the `bundle.records` that the pipeline gives to a plugin for one ingest.

### Searching

`search.py` holds what Team Mind does with a search, whatever store the records are in:

- The store only finds: `find_nearest` the records by their distance, and `find_best_rated` those by their score. Both are part of `RecordStore`, the interface that a store implements ([ADR-012](ADRs/ADR-012-storage-interface.md)).
- `find_by_meaning` ranks. It asks the store for a few times as many of the nearest records as are needed, and takes a part of each one's score off its distance, so that a good score can lift a record over nearer ones.
- `ask_tenants` asks the same of several tenants, one after the other. `search_tenants` ranks the answers together and shows them as the tools do.

### Reading

These also go through `RecordStore`:

- `documents_at(uri)` reads the whole documents under a URI with their segments, for `get_full_document` and `get_document_segments`. `feedback_at(uris)` lists the ratings with their reasons, for `list_feedback`. What a URI can stand for, in which order, is worked out by `addresses_to_try` in `file_uris.py`.
- `versions_at(uri, plugin)` tells the ingestion pipeline what a plugin has stored from a source, for the `IngestionContext`.
- `each_record(record_type)` and `replace_vector(record, vector)` are for `reindex`, which gives every record a new vector after the model has changed.

### Scatter-Gather Query Flow

```mermaid
sequenceDiagram
    participant Tool as Search tool
    participant Search as search_tenants
    participant SA1 as RecordStore<br/>(user-123)
    participant SA2 as RecordStore<br/>(user-456)

    Tool->>Search: query, tenant_ids=["user-123","user-456"], limit=5
    Search->>SA1: find_nearest(vector, limit=20)
    SA1-->>Search: nearest records
    Search->>SA2: find_nearest(vector, limit=20)
    SA2-->>Search: nearest records
    Search->>Search: rank by distance and score, keep the best 5
    Search-->>Tool: [{id, final_rank, tenant_id, ...}, ...]
```

A lower `final_rank` is better. Without a query, the records are ranked by `weight_rank`, where a higher one is better.

When `tenant_ids` is omitted, all registered tenants are queried (full scatter-gather). Every result dict always includes `tenant_id` for consistent output.

`semantic_search` and `retrieve_documents` always search this way. `get_full_document`, `get_document_segments`, `provide_feedback` and `list_feedback` act on one tenant, given by `tenant_id`, because a URI or an id is unique only within a tenant. The two feedback tools require it; the others use `"default"` when it is left out.

A tenant that can't be read is left out with a warning in the log, if another one has results. If nothing was found and a tenant couldn't be read, the call is an error.

### Metadata Search

The `metadata` JSON column is queryable at search time through the `SearchFilters` that the store's `find_nearest` and `find_best_rated` take, and through `metadata_filters` on the `semantic_search` and `retrieve_documents` tools:

```python
metadata_filters = {"interest_category": "sports", "league": "nfl"}
# → WHERE json_extract(d.metadata, '$.interest_category') = 'sports'
#     AND json_extract(d.metadata, '$.league') = 'nfl'
```

Metadata filter keys are validated against `^[A-Za-z0-9_]+$` before SQL interpolation to prevent injection. A value matches only a field of the same type, so `"3"` doesn't find the number 3. Filters compose with existing `plugin` and `record_type` filters.

**Vector query is optional.** `find_best_rated`, `semantic_search` without a `query`, and `retrieve_documents` with `query_mode: "weight"` take no query. Results are ranked by composite weight score (`usage_score * decay`) descending — enabling pure metadata queries without semantic similarity.

### Structural Fields vs. Metadata Fields

| | First-class columns | Metadata fields |
|---|---|---|
| **Purpose** | Framework routing, identity, and system behavior | Domain-specific attributes for query-time filtering |
| **When used** | Ingestion-time routing + query-time filtering (`plugin` and `record_type` only) | Query-time filtering only |
| **Who controls** | Framework / pipeline | Plugins / domain logic |
| **Examples** | `plugin`, `record_type`, `semantic_type`, `media_type` | `interest_category`, `league`, `destination`, `price_range` |
| **Indexed** | Dedicated B-tree indexes (none on `media_type`) | `json_extract` (per-query) |

**The rule:** If the framework/pipeline needs it to make routing or identity decisions, it's a column. If only consumers need it at query time for filtering, it belongs in `metadata`.

## Document Segments (SPEC-011)

SPEC-011 (ADR-009) introduces a formal **parent-child relationship** on the `documents` table, formalizing the micro-document pattern that MarkdownPlugin and other chunking plugins already follow.

### Segment Model

```mermaid
graph TD
    P["Parent Document\n(record_type=markdown_source)\nno vector, no weight"]
    C1["Segment 0\n(record_type=markdown_chunk)\nuri=file://doc.md#chunk-0"]
    C2["Segment 1\n(record_type=markdown_chunk)\nuri=file://doc.md#chunk-1"]
    P --> C1
    P --> C2
```

- **Parent documents** (`parent_id = NULL`, no children vector/weight): logical containers that hold document-level metadata. Never appear in search results: KNN search needs a vector, and ranking by weight needs a weight row. Score is derived as the average of non-tombstoned children's `usage_score` at query time.
- **Segments** (`parent_id = <doc_id>`): independently searchable and ratable atoms. Each has its own URI, vector, and `doc_weights` row.

### Schema Addition

```sql
ALTER TABLE documents ADD COLUMN parent_id INTEGER REFERENCES documents(id);
CREATE INDEX idx_documents_parent_id ON documents(parent_id);
```

`parent_id = NULL` (the default) means the row is either a standalone document or a parent. All existing plugins continue to work without changes.

### Cascade Deletes

Deleting a parent (`delete`, given its URI, plugin and record type) also deletes all child segments, their vectors, and their weight rows. Deleting a single segment removes only that segment — the parent and siblings are unaffected.

## Key Architectural Decisions

1. **Client-Side Orchestration:** The MCP Server does not need a heavy internal orchestrating LLM for retrieval. It exposes all plugin tools to the AI client, allowing the client (Claude/Cursor) to orchestrate its own deterministic tool calls.
2. **Reliability Seeding (replaces Librarian):** Rather than a synchronous inline Librarian gatekeeper, reliability is seeded at ingestion time via a three-layer model (caller hint → plugin default → 0.0). High-quality sources rank higher immediately; the platform's scoring system handles refinement over time via feedback signals.
3. **Embedded Relational/Document Storage (MVP):** Phase 1 skips flat files and avoids massive MongoDB deployments by utilizing an embedded database (e.g., SQLite with JSON/Vector extensions, or DuckDB). SQLite reads JSON text with `json_extract`, allowing us to store and query arbitrary plugin metadata/documents just like MongoDB, alongside vector embeddings, entirely in process.
4. **Tenant Sharding at File Level (SPEC-010):** Each tenant gets its own SQLite file. KNN vector search operates on exactly the right dataset by construction — no post-filter selectivity problem. `Storage` gives out the records of one tenant at a time. Processors get a single `RecordStore` and don't deal with tenancy; plugins whose tools read storage get the `Storage`. See [ADR-010](ADRs/ADR-010-tenant-sharding.md).
5. **Document Segments (SPEC-011):** The micro-document pattern (one row per ratable knowledge atom) is formalized with an explicit `parent_id` column. Parents provide grouping context and aggregate scoring; segments are the searchable, independently-weighted units. Backward compatible — existing plugins are unaffected. See [ADR-009](ADRs/ADR-009-document-segments.md).
6. **Structured Ingestion Contracts (SPEC-012):** A validated external push endpoint (`submit_structured`) plus the platform's first schema enforcement. JSON Schema is the IDL (chosen over Protobuf/Pydantic for MongoDB `$jsonSchema` portability), record writes go through one canonical, self-validating `write_record`, and every record type must declare a mandatory schema describing its `metadata` payload 1:1. Raw content may also be supplied by value; a framework-owned decoder was rejected (no universal IR). See [ADR-011](ADRs/ADR-011-structured-ingestion-contracts.md).
7. **Storage Interface (SPEC-013):** Team Mind and its plugins store and find records through `Storage` and `RecordStore`, which speak of records and sources, not of SQL. Each call is a whole step, so there are no transactions to hold open. The store finds the nearest records, and Team Mind ranks them. SQLite is the first store behind the interface. Postgres takes its place next, and MongoDB could follow. See [ADR-012](ADRs/ADR-012-storage-interface.md).
