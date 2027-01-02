# Plugin Developer Guide

> How to build plugins for Team Mind. This is the starting point for anyone extending the system.

## What You Control

When you build a plugin, you own:

1. **Your record types** — You declare what types of documents your plugin produces (e.g., `user_interest`, `trip_review`, `code_signature`). These are namespaced to your plugin automatically (`your_plugin:your_record_type`), so two plugins may use the same name. The one exception is a `submittable` record type (see [Authoring a Submittable Record Type](#authoring-a-submittable-record-type-structured-push)): an external caller names it without a plugin, so only one plugin may declare that name as submittable.

2. **Your metadata schema** — The `metadata` JSON column is yours. Store whatever structure you need per document — free-form fields, nested objects, arrays. You declare a **JSON Schema** describing this payload; it is your design, but as of SPEC-012 it is **mandatory and enforced on every write** (see [Record Type Schemas Are Mandatory and Enforced](#record-type-schemas-are-mandatory-and-enforced)).

3. **Your storage mode per document** — For each document you ingest, you choose:
   - **Pointer mode**: Store a URI reference. The content lives externally (file, URL, API) and is fetched live on demand. Best for stable, long-lived sources.
   - **Embedded mode**: Store the full content directly in the `metadata` JSON under a `local_payload` key. Best for ephemeral content, user input, or anything without a stable external URL.
   - You can mix both modes freely within the same record type.

4. **Your MCP tools** — You define what tools AI agents can call and what those tools do. Tools are your plugin's public API.

5. **Your ingestion logic** — You decide which URIs from a bundle are relevant, how to process them, how to chunk/transform content, and what to store.

6. **Your observation reactions** — You decide what to do when other plugins finish ingesting (auditing, notifications, cross-plugin triggers).

## What the Platform Provides

You don't build these — they're shared infrastructure:

- **The `documents` table** — A per-tenant table with columns: `id`, `uri`, `plugin`, `record_type`, `metadata` (JSON), plus `content_hash`, `plugin_version`, `semantic_type`, `media_type`, and `parent_id`. Your plugin writes rows tagged with your plugin name and record type. Other plugins can read your data by querying your record type.
- **The `vec_documents` table** — Vector embeddings linked to document rows. Used for semantic (KNN) search.
- **The `doc_weights` table** — Per-document relevance scores, decay configuration, and tombstone flag. Platform-managed.
- **The `feedback_log` table** — Every feedback call, with its reason. Platform-managed.
- **The `PluginRegistry`** — Handles registration, tool routing, and record type catalog. You register; it routes.
- **The `IngestionPipeline`** — Two-phase pipeline: routes bundles to the processors enabled for their semantic and media types (Phase 1), then notifies observers with structured events (Phase 2). Injects the correct per-tenant `StorageAdapter` into `bundle.storage` before calling your processor.
- **The `TenantStorageManager`** — Manages per-tenant SQLite databases. For processors, the pipeline resolves the correct adapter and injects it via `bundle.storage`. Tools ask it for an adapter (see below).
- **Cross-plugin queries** — Any plugin can query by `plugins` and/or `record_types` lists. If your data is useful to others, they can discover it via `list_record_types` and query it via `semantic_search`.

### Tenant Transparency

**Processors are tenant-unaware by design.** Your `process_bundle` method receives a `bundle` with `bundle.storage` already pointing to the correct per-tenant `StorageAdapter`. You write to `bundle.storage` — the pipeline and `TenantStorageManager` handle all tenant routing.

Tenant routing is a pipeline/manager concern, not a processor concern: in `process_bundle`, use `bundle.storage` and nothing else.

**Tools are different.** A tool call carries no bundle, so a `ToolProvider` that reads or writes data keeps its own storage. A plugin loaded with `register_plugin` is constructed with the `TenantStorageManager`, not with a `StorageAdapter`. Ask it for the adapter you need before you call a storage method:

```python
from typing import Any

from mcp.types import TextContent, Tool

from team_mind_mcp.plugins import ToolProvider
from team_mind_mcp.tenant_manager import TenantStorageManager


class MyToolPlugin(ToolProvider):
    def __init__(self, storage: TenantStorageManager) -> None:
        self._tenants = storage

    @property
    def name(self) -> str:
        return "my_tool_plugin"

    def get_tools(self) -> list[Tool]:
        return [
            Tool(
                name="list_top_uris",
                description="List the addresses of the best rated records.",
                inputSchema={
                    "type": "object",
                    "properties": {"tenant_id": {"type": "string"}},
                },
            )
        ]

    async def call_tool(
        self, name: str, arguments: dict[str, Any]
    ) -> list[TextContent]:
        if name != "list_top_uris":
            raise ValueError(f"Unknown tool: {name}")

        storage = self._tenants.get_adapter(arguments.get("tenant_id", "default"))
        best = await storage.find_best_rated(limit=10)
        uris = [record.uri for record in best]
        return [TextContent(type="text", text="\n".join(uris))]
```

Get the adapter again after you wait for anything but the adapter itself, such as an embedding or a download: only 64 tenants stay open, and another call may have closed yours. To hold on to one, use `with self._tenants.keep_open(tenant_id) as storage:`. The pipeline does that for `bundle.storage`.

`get_adapter` raises `ValueError` for a tenant that does not exist or whose id doesn't name a folder of its own. In the query examples below, `storage` is such an adapter.

## Plugin Interfaces

There are three interfaces. Pick any combination depending on what your plugin does:

| Interface | Role | When to use |
|-----------|------|-------------|
| **ToolProvider** | Expose tools to AI clients | You want AI agents to call your plugin's functionality |
| **IngestProcessor** | Do ingestion work (parse, chunk, store) | You want to process raw URIs and write documents to storage |
| **IngestObserver** | React to completed ingestion | You want to know when other plugins have finished ingesting (audit, notify, trigger) |

Common combinations:

| Pattern | Example | Use Case |
|---------|---------|----------|
| ToolProvider only | `DocumentRetrievalPlugin` | Query/action tools, no ingestion |
| IngestProcessor only | *(future)* Metrics collector | Silently processes documents |
| IngestObserver only | *(future)* Audit plugin | Reacts when ingestion completes |
| ToolProvider + IngestProcessor | `MarkdownPlugin` | Ingests AND exposes search tools |
| ToolProvider + IngestObserver | *(future)* Dashboard plugin | Tools AND reacts to ingestion |

### ToolProvider — Expose tools to AI clients

```python
from typing import Any

from mcp.types import TextContent, Tool

from team_mind_mcp.plugins import RecordTypeSpec, ToolProvider


class MyPlugin(ToolProvider):
    @property
    def name(self) -> str:
        return "my_plugin"

    @property
    def record_types(self) -> list[RecordTypeSpec]:
        return [
            RecordTypeSpec(
                name="my_data_type",
                description="What this document type represents.",
                # A JSON Schema describing the metadata payload 1:1. Mandatory
                # and enforced on every write (SPEC-012). Envelope fields
                # (uri, id, plugin, ...) must NOT appear here.
                schema={
                    "type": "object",
                    "properties": {
                        "field_a": {"type": "string", "description": "..."},
                        "field_b": {"type": "integer", "description": "..."},
                    },
                    "required": ["field_a"],
                },
            )
        ]

    def get_tools(self) -> list[Tool]:
        return [
            Tool(
                name="my_tool",
                description="What this tool does.",
                inputSchema={
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                },
            )
        ]

    async def call_tool(
        self, name: str, arguments: dict[str, Any]
    ) -> list[TextContent]:
        if name != "my_tool":
            raise ValueError(f"Unknown tool: {name}")

        # Your logic here
        return [TextContent(type="text", text=f"You asked: {arguments['query']}")]
```

The gateway checks each call against your tool's `inputSchema`, and refuses one that doesn't fit before `call_tool` runs. An option that the schema doesn't name is refused too, so that a caller hears about a typo. If your tool takes options that it can't name, set `"additionalProperties": True` in the schema. The gateway can only tell for a schema that lists all its options under `properties`: one without `properties`, or with a keyword like `oneOf`, `allOf` or `$ref` beside it, is used as you wrote it.

The check covers the items of a list too, so one bad item refuses the whole call. If your tool takes a batch and should answer for each item by itself, name that argument beside the tool's name, and check its items in `call_tool`:

```python
class MyPlugin(ToolProvider):
    lists_judged_by_item = {"add_records": {"records"}}
```

### IngestProcessor — Process incoming documents

Processors receive raw URIs, do the heavy lifting (parsing, chunking, embedding), write to storage, and return `IngestionEvent` objects describing what they wrote.

```python
from team_mind_mcp.file_uris import path_from_uri
from team_mind_mcp.plugins import (
    IngestionBundle,
    IngestionEvent,
    IngestProcessor,
    RecordTypeSpec,
)
from team_mind_mcp.toolkit import write_record


class MyIngestionPlugin(IngestProcessor):
    # No storage injected in constructor — the pipeline injects it via bundle.storage

    @property
    def name(self) -> str:
        return "my_ingestion_plugin"

    @property
    def record_types(self) -> list[RecordTypeSpec]:
        return [
            RecordTypeSpec(
                name="processed_item",
                description="An item extracted during ingestion.",
                schema={
                    "type": "object",
                    "properties": {
                        "summary": {"type": "string"},
                        "local_payload": {"type": "string"},  # embedded mode only
                    },
                    "required": ["summary"],
                },
                embed_source=["summary"],  # write_record vectorizes this field
            )
        ]

    async def process_bundle(self, bundle: IngestionBundle) -> list[IngestionEvent]:
        doc_ids: list[int] = []
        processed_uris: list[str] = []

        # Resolve the record type spec once; write_record needs it. Stamp the
        # plugin so the envelope records the right owner even when this plugin is
        # used un-registered (e.g. a direct process_bundle call in a test).
        spec = next(rt for rt in self.record_types if rt.name == "processed_item")
        spec.plugin = self.name

        for uri in bundle.uris:
            if not uri.endswith(".md"):
                continue

            # The caller may supply the content inline (see "Raw Content by
            # Value"); such a URI is only an identity key and can't be fetched.
            if uri in bundle.contents:
                content = bundle.contents[uri]
            else:
                try:
                    content = _read_file(uri)
                except (OSError, ValueError) as error:
                    bundle.failures[uri] = str(error)  # The caller is told why.
                    continue
            processed_uris.append(uri)

            # Pointer mode: store what search needs; the full content stays at
            # the source. For embedded mode, also put the content itself in the
            # payload, as "local_payload".
            # Inline content has no source to go back to, so the pipeline adds
            # that for you.
            payload = {"summary": content[:200]}

            # Write through the canonical path. write_record validates the payload
            # against the schema, embeds embed_source, hashes, seeds reliability
            # (bundle.reliability_hint -> default -> 0.0), and inserts, or updates
            # the record already stored for this uri. No manual embedding or
            # save_payload — those bypass schema validation.
            doc_id = write_record(
                bundle.storage,
                "processed_item",
                payload,
                uri,
                spec=spec,
                reliability_hint=bundle.reliability_hint,
                context=bundle.contexts.get(uri),
                plugin_version=self.version,  # stored only if you pass it
            )
            doc_ids.append(doc_id)

        # Return events describing what you wrote
        if not processed_uris:
            return []
        return [
            IngestionEvent(
                plugin=self.name,
                record_type="processed_item",
                uris=processed_uris,
                doc_ids=doc_ids,
                semantic_types=bundle.semantic_types,
                tenant_id=bundle.tenant_id,
            )
        ]


def _read_file(uri: str) -> str:
    return path_from_uri(uri).read_text(encoding="utf-8")
```

### IngestObserver — React to completed ingestion

Observers don't process raw URIs. They receive structured `IngestionEvent` objects **after** all processors have finished, describing what was written. Use this for auditing, notifications, cross-plugin triggers, or any reaction to "something was just ingested."

```python
from team_mind_mcp.plugins import IngestionEvent, IngestObserver


class AuditPlugin(IngestObserver):
    @property
    def name(self) -> str:
        return "audit_plugin"

    async def on_ingest_complete(self, events: list[IngestionEvent]) -> None:
        for event in events:
            if event.plugin == "java_plugin" and event.record_type == "code_signature":
                # Java code was updated — trigger compliance audit
                await self._run_audit(event.uris)

    async def _run_audit(self, uris: list[str]) -> None: ...  # Your audit here
```

**What's in an IngestionEvent:**
```python
@dataclass
class IngestionEvent:
    plugin: str                 # Which processor wrote the data
    record_type: str            # What record type was written
    uris: list[str]             # Which source URIs were processed
    doc_ids: list[int]          # IDs of the document rows written (inserted or updated)
    semantic_types: list[str]   # Input semantic types (empty for structured push)
    tenant_id: str              # Which tenant shard was written to (default: "default")
```

### Combining interfaces

```python
# Ingest AND expose tools (like MarkdownPlugin)
class MyFullPlugin(ToolProvider, IngestProcessor):
    # Implement: name, record_types, get_tools, call_tool, process_bundle
    ...

# Tools AND react to ingestion
class MyDashboard(ToolProvider, IngestObserver):
    # Implement: name, get_tools, call_tool, on_ingest_complete
    ...
```

## The Two-Phase Ingestion Pipeline

When documents are ingested, the pipeline runs in two phases:

```
Phase 1 — Processing (parallel):
  Raw URIs → IngestionBundle → routed to the matching IngestProcessors
  → Each processor writes documents, returns IngestionEvents

Phase 2 — Observation (parallel, after Phase 1 completes):
  Collected IngestionEvents → broadcast to all IngestObservers
  → Each observer reacts to what was written
```

Records pushed with `submit_structured` skip the processors. The pipeline checks and stores them itself, and phase 2 is the same:

```
Phase 1 — Writing:
  Records → each one checked against the schema of its record type
  → Each valid one stored under the plugin that owns the record type

Phase 2 — Observation: as above
```

**Key guarantee:** Observers never run until all processors have finished. When your observer receives events, the data is committed and queryable. For the same reason an observer that raises is logged and does not affect the caller's result or the other observers. A processor that raises is logged too, and the caller is told which plugin failed and why. What the other processors stored still counts and still reaches the observers, but the failed one's events are lost, although records it had already written stay.

**The caller is told what became of each item**, and your processor supplies the facts. An item that one of your events names was stored. For an item you couldn't read or store, set `bundle.failures[uri]` to the reason, leave it out of your events and go on with the others. Any other item counts as one that had nothing new to store. When several processors get the same item, one of them storing it is enough. Otherwise one that couldn't read it, or that raised, counts before one that had nothing to store.

## Storage: How Your Data Lives in the Database

The `documents` table is shared, but your data is yours:

```
┌──────────────────────────────────────────────────────────────────────┐
│                          documents table                             │
├────┬──────────────────┬───────────────────┬─────────────┬───────────┤
│ id │ uri              │ plugin            │ record_type │ metadata  │
├────┼──────────────────┼───────────────────┼─────────────┼───────────┤
│  1 │ file:///d.md     │ markdown_plugin   │ md_source   │ {count…}  │
│  2 │ …/d.md#chunk-0   │ markdown_plugin   │ md_chunk    │ {chunk…}  │
│  3 │ user://input     │ travel_plugin     │ interest    │ {local…}  │
│  4 │ https://dest.com │ travel_plugin     │ dest_info   │ {name…}   │
│  5 │ file:///code.py  │ ast_plugin        │ signature   │ {func…}   │
└────┴──────────────────┴───────────────────┴─────────────┴───────────┘

 Your plugin's rows are scoped by the `plugin` and `record_type` columns.
 Other plugins can query your data by record_type, but you own it.
```

**Key points:**
- The `plugin` column marks ownership. `write_record` takes it from `spec.plugin`, so set that to your plugin's `name`. The lower-level storage methods take it as `plugin=`.
- The `record_type` column is whatever you declared in your `record_types` property. One plugin can have multiple record types.
- The `metadata` column is a JSON blob — you define its shape. Your record type's `schema` is a JSON Schema that both tells others what to expect **and is enforced on every write** (SPEC-012): a payload that fails it is rejected and nothing is stored. The `metadata` you store is the validated payload, 1:1. The pipeline adds one key, `_sent_text`, to a document whose text was sent by value.
- The `uri` column identifies the record. For embedded content, it can be any identifier you choose (e.g., `user://preferences/hiking`).
- **A record's identity is `(uri, plugin, record_type)`.** `write_record` keeps one record per identity: a second write to the same three updates the first. When one source yields several records of one type, give each its own URI (`file:///d.md#chunk-0`, `file:///d.md#chunk-1`).
- **File URIs reach your processor percent-escaped**, as `Path.as_uri()` writes them (`file:///my%20notes.md`), also when they come with inline content. A caller may leave spaces and accents as they are, but has to write a `#`, `?` or `%` in a name as `%23`, `%3F` or `%25`. To open a file URI, use `path_from_uri` from `team_mind_mcp.file_uris`, not the text after `file://`.
- **A file has one address, whichever path leads to it.** `..` and linked folders are resolved first, also for `submit_structured`, whose reply still names the address as the caller wrote it. A link to a file is a document of its own, because its name tells how to read it. Only the `ingest` command, when it is given a link whose name has no known extension (`latest`), stores the file that the link leads to. If a linked folder is pointed elsewhere (`current` from `v1` to `v2`), its files get new addresses, and the documents under the old ones stay.

## Querying Data (Yours or Other Plugins')

```python
from team_mind_mcp.embedding import embed_text
from team_mind_mcp.search import find_by_meaning
from team_mind_mcp.storage import SearchFilters

vector = await asyncio.to_thread(embed_text, "somewhere to hike")
storage = self._tenants.get_adapter(tenant_id)

# Query your own data
mine = SearchFilters(plugins=["my_plugin"], record_types=["my_data_type"])
records = await find_by_meaning(storage, vector, limit=10, filters=mine)

# Query another plugin's data (cross-plugin)
travel = SearchFilters(plugins=["travel"], record_types=["interest", "dest_info"])
records = await find_by_meaning(storage, vector, limit=10, filters=travel)

# Query across all plugins (no filters)
records = await find_by_meaning(storage, vector, limit=10)
```

Each record that is found has its `id`, `uri`, `plugin`, `record_type`, `metadata`, `score` and `parent_id`, and its `distance` from the vector. They come best first: by their distance, less a part of what time has left of their score. `storage.find_nearest` finds records by their distance alone.

The filters for plugins and record types accept **lists**, so you can query several in a single call.

### Metadata Filters

The `metadata` JSON column is queryable at search time through optional equality filters:

```python
football = SearchFilters(metadata={"interest_category": "sports", "league": "nfl"})
records = await find_by_meaning(storage, vector, limit=10, filters=football)
```

Metadata filters compose with `plugins` and `record_types` filters. All filter keys must match `^[A-Za-z0-9_]+$` (alphanumeric and underscores only). A value matches only a field of the same type, so `"3"` doesn't find the number 3.

Callers can use the same filters in `semantic_search` and `retrieve_documents`, where the ones on metadata are called `metadata_filters`. A `semantic_search` without a `query` ranks the records by their score.

**Without a vector:** `storage.find_best_rated(limit=10, filters=football)` takes the same filters, and finds the records with the best scores. They come in the order of their `score_left`, which is what time has left of the score.

### Structural Fields vs. Metadata Fields

This distinction determines what you should put in first-class columns vs. what goes in the `metadata` JSON:

| | First-class columns | Metadata fields |
|---|---|---|
| **Purpose** | Framework routing, identity, system behavior | Domain-specific attributes for query-time filtering |
| **Who controls** | Framework / pipeline | Your plugin |
| **Examples** | `plugin`, `record_type`, `semantic_type`, `media_type` | `interest_category`, `league`, `destination`, `price_range` |
| **How to filter** | `plugins` and `record_types` arguments (fast, indexed); there is no search filter on the other two | `json_extract` (per-query) |

**The rule:** If the framework/pipeline needs it to make routing or identity decisions, it's a column. If only your plugin's consumers need it at query time for filtering, it belongs in `metadata`.

## Understanding the Three-Type Model

SPEC-008 (ADR-007) introduces three distinct type concepts. If you're building a processor, you need to understand all three:

| Type | What it answers | Set by | Example |
|------|----------------|--------|---------|
| **Semantic type** | "What does this data *mean*?" | Ingestion caller | `architecture_docs`, `payment_service` |
| **Media type** | "How is this data *encoded*?" | File extension, or the caller for text sent by value | `text/markdown`, `text/x-java` |
| **Record type** | "What did the plugin *produce*?" | Plugin, at write time | `markdown_chunk`, `code_signature` |

Previously called `doctype`, record type is the plugin-scoped output concept. Semantic type and media type are new columns on `documents` added in SPEC-008.

The first two are independent: one semantic type can hold several media types. `payment_service` might be given `design.md` (`text/markdown`), `Payment.java` (`text/x-java`) and `rates.json` (`application/json`). Each processor registered for `payment_service` gets only the items whose media type it supports.

Keep these distinct when you author record types. **`record_type` is not `semantic_type`.** A `semantic_type` labels what raw *input* means and can fan out to many record types (`meeting` → `meeting_metrics` + `architecture_strawman`). A `record_type` is what your plugin *produced*. The structured-push path below routes purely by `record_type` — the caller has already refined the input, so there is no input-semantic fan-out to resolve.

## Record Type Schemas Are Mandatory and Enforced

As of SPEC-012 (ADR-011), a record type's `schema` is no longer advisory. Two rules now hold for **every** record type you declare — submittable or not:

1. **The schema is mandatory.** It must be a **non-empty JSON Schema** (`{"type": "object", "properties": {...}}`). Registration rejects a plugin whose record type has a missing or empty schema, an invalid schema, or one without `"type": "object"` at its root. That last rule catches a bare property map (`{"name": {"type": "string"}}`), which JSON Schema would accept and then use to validate nothing.
2. **It is enforced on every write.** Write through the canonical `write_record` path (below), which validates the payload against the schema and **rejects it — writing nothing — on failure**. This holds for external pushes *and* for a plugin writing its own refined output. The lower-level storage methods, such as `save_payload`, validate nothing.

Create a `RecordTypeSpec` for each plugin. Registration writes the plugin's name into it, so it refuses an object that another registered plugin has declared. Plugins can share the schema.

The schema describes the **`metadata` sub-document (the payload) 1:1** — nothing else. Envelope fields live on the containing record and **must not** appear as schema properties:

```python
# Envelope fields (framework-owned, on the record — NOT in your payload schema):
#   id, uri, plugin, record_type, parent_id, semantic_type, media_type,
#   plugin_version, content_hash, vector, tenant
```

An unknown payload field is accepted unless your schema sets `"additionalProperties": false` (only `_sent_text` is always refused by `submit_structured`).

For `submittable` record types the registration guard actively rejects a schema that declares any of these envelope fields as a property, and rejects a second declaration of the same submittable record type (one declarer per submittable `record_type`).

**Payload field naming:** use `snake_case`, 1:1 with the stored key (no aliasing), and never flatten — the payload stays nested under `metadata`. Because storage and queries are by name, **renaming a payload field is storage-breaking** (it orphans existing rows and stored queries); adding a field is safe.

## The Canonical Write Path: `write_record`

All record writes go through one toolkit method, `team_mind_mcp.toolkit.write_record`. The framework uses it on the structured-push path, and your plugin should use it on the raw path so your writes are validated like everything else. It owns validation, embedding, hashing, reliability seeding, and idempotency in one place:

```python
from team_mind_mcp.toolkit import write_record, RecordValidationError

# spec is the RecordTypeSpec for this record_type. Set its plugin: write_record
# stores spec.plugin as the record's owner. (Registration sets it on the specs it
# reads, but a record_types property that builds new specs returns them without it.)
spec = next(rt for rt in self.record_types if rt.name == "processed_item")
spec.plugin = self.name

try:
    doc_id = write_record(
        bundle.storage,                 # the per-tenant StorageAdapter
        "processed_item",               # record_type (routing / ownership key)
        {"summary": "..."},             # payload — stored 1:1 as metadata
        uri,                            # identity, with plugin and record_type
        spec=spec,                      # keyword-only from here on
        reliability_hint=bundle.reliability_hint,  # top rung of the SPEC-007 ladder
        context=bundle.contexts.get(uri),          # optional — see below
        parent_id=parent_id,            # optional — link a segment to its parent
        semantic_type=",".join(bundle.semantic_types) or None,  # envelope fields, raw path only
        media_type=media_type,
        plugin_version=self.version,    # pass it, or every re-ingest looks like a version change
        vector=None,                    # optional — see "Embedding many records at once"
    )
except RecordValidationError as exc:
    # Payload failed the record type's JSON Schema — nothing was written.
    # exc.errors is a list of structured "<path>: <message>" strings.
    ...
```

What `write_record` does, in order: **(1) validate** the payload against `spec.schema` (reject on failure, write nothing); **(2) embed** the text at `spec.embed_source` if declared, else store no vector; **(3) content_hash** the payload; **(4) seed reliability** via the SPEC-007 ladder (`reliability_hint` → `spec.default_reliability` → `0.0`); **(5) idempotency** — insert a new row, or update the existing one in place (preserving its `doc_id` and its earned weight); **(6) store** the payload 1:1 as `metadata`. It returns the `doc_id`.

**Insert or update** is decided by identity: if a row with the same `(uri, plugin, record_type)` exists, it is updated. `context` only says which row to prefer if there are several; leaving it out does **not** force an insert. To start fresh, delete the old row first (see [Updating and replacing documents](#updating-and-replacing-documents)).

| Field | On insert | On update |
|---|---|---|
| payload, `content_hash`, vector | written | replaced (the vector is added or removed if `embed_source` was) |
| `plugin_version`, `semantic_type`, `media_type`, `parent_id` | written; if omitted, `"0.0.0"`, empty, empty, `NULL` | replaced if passed, otherwise unchanged |
| reliability (`reliability_hint`, `default_reliability`) | seeds `usage_score` | ignored; the earned score stays (one out of range is still refused) |
| `decay_half_life_days` | copied from the spec | copied from the spec again |

> Parents are the one exception: a SPEC-011 parent (via `save_parent`) has no vector and no weight row, so it is not written through `write_record`. Validate the parent payload explicitly with `validate_record(payload, spec.schema)` (as MarkdownPlugin does), then call `save_parent`. Segments go through `write_record` as normal.

## Declaring an Embed Source

A record type declares which payload field(s) to vectorize via `embed_source`, a list of dotted field paths. `write_record` concatenates the text at those paths and embeds it:

```python
RecordTypeSpec(
    name="markdown_chunk",
    description="A paragraph-level chunk extracted from a markdown document.",
    schema={
        "type": "object",
        "properties": {"chunk": {"type": "string"}},
        "required": ["chunk"],
    },
    embed_source=["chunk"],          # vectorize payload["chunk"]; record is vector-searchable
)
```

- `embed_source` set → the record gets a vector and is findable via `semantic_search`.
- `embed_source` omitted (`None`) → no vector; the record is metadata-only, still findable via SPEC-010 metadata search.
- List the `embed_source` fields in the schema's `required`. A field missing from a payload is skipped, and if all of them are missing the record is embedded as empty text, which matches nothing useful.
- The model reads the first 384 tokens of a text, which is about 250 English words. Whatever comes after them doesn't count in a search, so split longer texts into several records.

### Embedding many records at once

Embedding takes a moment for each text. `write_record` does it for you, but it holds up everything else meanwhile, and inside `storage.transaction()` it also keeps other programs from writing. A plugin that stores many records does it beforehand, in the background, and hands the vectors over:

```python
from team_mind_mcp.embedding import embed_in_background
from team_mind_mcp.toolkit import text_to_embed

texts = [text_to_embed(payload, spec) or "" for payload in payloads]
vectors = await embed_in_background(texts)  # one vector for each text, in order
for uri, payload, vector in zip(uris, payloads, vectors):
    write_record(bundle.storage, spec.name, payload, uri, spec=spec, vector=vector)
```

`text_to_embed` returns the text that `embed_source` names, or `None` without an `embed_source`. A `vector` is ignored for such a record type.

The text of a stored record has to be all that its vector depends on, because `team-mind-mcp reindex` makes the vectors again from the stored records. It does that only for the record types of plugins that are registered at the time.

## Authoring a Submittable Record Type (Structured Push)

`submittable` opens a record type to **external push** via the `submit_structured` MCP tool — a caller (an AI agent in its own harness, or a deterministic tool) that has *already refined* a record hands you the finished instance, and the framework validates and writes it. This is a **separate axis from validation**: `submittable=True` only controls external-push exposure; it does *not* change whether validation happens (every record type is validated regardless).

Declare one on a `ToolProvider` or `IngestProcessor` plugin:

```python
RecordTypeSpec(
    name="service_profile",
    description="A refined profile of a service, pushed by an external agent.",
    schema={                              # MANDATORY — describes the metadata payload only
        "type": "object",
        "properties": {
            "service_name": {"type": "string"},
            "language":     {"type": "string"},
            "summary":      {"type": "string"},
        },
        "required": ["service_name", "summary"],
    },
    submittable=True,                     # exposes it to submit_structured
    embed_source=["summary"],             # optional — vectorize the summary
    default_reliability=0.8,              # optional — middle rung of the SPEC-007 ladder
)
```

Registration enforces: a valid, non-empty schema (as for every record type), **no envelope fields** in the schema, and a **single submittable declarer** for the name. There is **no `semantic_types` field** on `RecordTypeSpec` — pushed routing is by `record_type` alone.

### What `submit_structured` accepts

```json
{
  "tool": "submit_structured",
  "arguments": {
    "records": [
      {
        "record_type": "service_profile",
        "payload": {"service_name": "billing", "language": "python", "summary": "..."},
        "uri": "service://billing",
        "reliability_hint": 0.9
      }
    ],
    "tenant_id": "default"
  }
}
```

- **Batch, matching `ingest_documents`.** Each record `{record_type, payload, uri, reliability_hint?}` is validated and written **independently**. A single record is a one-element list.
- **`payload`** is validated against the record type's schema and stored 1:1 as `metadata`. **`uri`** is the identity key for idempotency and updates. **`reliability_hint`** is optional (top of the SPEC-007 ladder), and applies only when the record is first written.
- **Strict per record, best-effort across the batch.** A record that is malformed, invalid, not submittable, or fails to store returns its errors and writes nothing; valid siblings still land. There is no all-or-nothing rollback.
- **An empty `records` list is an error** (at least one record required).

The response is a per-record result list — `{"uri", "record_type", "status": "written", "doc_id"}` on success, or `{..., "status": "error", "errors": [...]}` when it was not written.

### Observers fire on pushed records too

A successful push emits an `IngestionEvent(record_type=…, doc_ids=[…], semantic_types=[])` and runs the same Phase-2 observer broadcast as the raw path. Observers subscribed by `record_type` (or plugin) fire normally. **Pushed events carry `semantic_types=[]`** — a pushed record has no input `semantic_type` — so subscribe by `record_type` if you want to react to pushes.

## Raw Content by Value (Inline `ingest_documents`)

`ingest_documents` accepts documents **by value** as well as by reference. Alongside `uris` (fetched by reference), you may pass a `documents` array whose items carry inline content. At least one of the two is required:

```json
{
  "tool": "ingest_documents",
  "arguments": {
    "documents": [
      {
        "uri": "mem://note/42",
        "content": "# Inline markdown\n\nSupplied directly, not fetched.",
        "media_type": "text/markdown"
      }
    ],
    "semantic_types": ["architecture_docs"]
  }
}
```

- `content` is a string, so this carries text. Binary formats still need a reference.
- When `content` is present the pipeline uses it directly — **no fetch** — and `media_type` is **required** (an inline URI has no extension to infer from). The `uri` is still the identity key. Case and parameters in `media_type` are ignored (`Text/Markdown; charset=utf-8` counts as `text/markdown`).
- If no enabled processor accepts an item, nothing is stored and the reply names it.
- One `uri` given twice with different sources (two contents, or a content and a reference) is rejected. Listing the same reference twice ingests it once.
- Each item is judged by itself. One that is malformed, rejected or cannot be read, such as a missing file, is named in the reply with the reason, and the rest of the batch goes ahead. The call itself doesn't count as an error, even when no item could be used, so read the reply.
- Omit `content` and the item is fetched by reference as before.
- Inline content is threaded to your processor via `bundle.contents[uri]` (and the declared media type via `bundle.declared_media_types[uri]`). **Decoding stays in your plugin** — there is no framework decoder or intermediate representation; use standard Python libraries.
- The caller may hold the only other copy, so the pipeline keeps inline text for you. When your processor stores a record under the item's URI, a copy of the text is added to it in the same transaction, or to the oldest if there are several, under the reserved metadata key `_sent_text` (so `submit_structured` refuses a record whose payload has that key). That way the text always belongs to the record, also when the URI is ingested twice at once. Every write to a record under the URI counts, also one that only changes its metadata. If you delete the record that holds the text while you process it, or make it a segment, the text moves to the oldest one that you leave there. For all this, store from `process_bundle` or a task that it starts, not from a task that serves several calls. The next text sent in for that URI replaces it. It is removed when your processor reads the URI's source and returns an event that names the URI, and so are the copies that other plugins had when yours started. So leave out of your events any URI that you skipped or couldn't read. Updating the record in place leaves it there. If you give the record a `local_payload`, that is kept instead.

```python
async def process_bundle(self, bundle: IngestionBundle) -> list[IngestionEvent]:
    for uri in bundle.uris:
        if uri in bundle.contents:
            content = bundle.contents[uri]        # supplied inline — no fetch
        else:
            content = _read_file(uri)             # by reference
        media_type = bundle.declared_media_types.get(uri) or get_media_type(uri)
        ...
```

## Available vs Enabled: Activation Model

Registered plugins exist in one of two states:

| State | Registered? | Has semantic types? | Processes content? |
|-------|------------|--------------------|--------------------|
| **Available** | Yes | No | No — idle |
| **Enabled** | Yes | Yes (specific types or `*`) | Yes, for matching types |

**Key rule: no semantic types = no processing.** A registered plugin with no semantic type associations is available but idle. This is intentional — newly installed plugins don't automatically process all content. An admin must explicitly enable processing for specific semantic types.

`["*"]` is a wildcard that opts the plugin into processing all semantic types (respecting media type filtering). It must be explicitly configured — it is not the default. Only the built-in Markdown plugin starts with it, when there is no `~/.team-mind.toml`; otherwise that file decides, until the plugin is [unregistered](#runtime-registration-dynamic-plugins).

## Declaring Your Media Type Capabilities

Processors declare which media types they can handle:

```python
class MyPlugin(IngestProcessor):
    @property
    def supported_media_types(self) -> list[str]:
        return ["text/markdown", "text/plain"]
```

Even in wildcard mode, your plugin only receives URIs matching these media types. The media type comes from the file extension. For text sent by value, the caller declares it.

## Registering Your Plugin

There are two ways to register plugins:

### Compile-time registration (core plugins)

Core plugins are registered in `cli.py` at server startup. You can optionally provide `semantic_types` to enable the plugin immediately:

```python
# Available but idle (no semantic types):
gateway.registry.register(markdown_plugin)

# Available and enabled for specific semantic types:
gateway.registry.register(markdown_plugin, semantic_types=["architecture_docs", "meeting_transcripts"])
```

### Runtime registration (dynamic plugins)

Plugins can be registered at runtime via the `register_plugin` MCP tool — no server restart needed:

```python
# Register and enable for specific semantic types:
register_plugin(
    module_path="my_plugins.travel.TravelPlugin",
    semantic_types=["travel_profile", "booking_data"]
)

# Register as available-only (no ingestion routing yet):
register_plugin(module_path="my_plugins.travel.TravelPlugin")

# Register a processor for some file types only:
register_plugin(
    module_path="my_plugins.travel.TravelPlugin",
    semantic_types=["*"],
    supported_media_types=["text/csv"]
)

# Register an observer for some events only:
register_plugin(
    module_path="my_plugins.audit.AuditPlugin",
    event_filter={"record_types": ["booking"]}
)

# Pass settings to the plugin's constructor:
register_plugin(
    module_path="my_plugins.travel.PriceWatchPlugin",   # __init__(self, currency)
    config={"currency": "EUR"}
)
```

The constructor gets each entry of `config` by name, and the `TenantStorageManager` as `storage`. Without a parameter of that name, the first one gets it, unless that is optional or in the config. Otherwise, a constructor with `**options` gets it as `storage`, if it can use that. A config that the constructor doesn't take is an error, and the plugin isn't registered. A plugin that was registered before and doesn't take its stored config is left out at the next start, with a warning in the log.

`supported_media_types` and `event_filter` replace what the plugin declares in the property of the same name. `"text/*"` stands for every text type. Giving a plugin an option that it has no use for, such as an `event_filter` for a plugin that isn't an observer, is an error.

Dynamically registered plugins:
- Are persisted to the `registered_plugins` table — they survive restarts, and take part when you run `team-mind-mcp ingest`
- Can be given other `semantic_types` or `supported_media_types` by calling `register_plugin` again, with the same `config` if they have one. The change counts from the next ingestion on, and what is left out stays as it is. To change anything else, unregister the plugin first.
- Can be unregistered via `unregister_plugin(plugin_name)`
- Can be listed via `list_plugins()`

Core plugins can be unregistered too. Those that only have tools are back after a restart. The built-in Markdown plugin stays away until you register `team_mind_mcp.markdown.MarkdownPlugin`, and then keeps the settings that you give there. Give it `semantic_types`, such as `["*"]`, because without them it is idle like any other plugin. `~/.team-mind.toml` no longer counts for it.

### What happens on registration:
- Your tools are added to the MCP tool catalog (visible to AI clients).
- Your record types are added to the record type catalog (discoverable via `list_record_types`).
- If you implement `IngestProcessor` **and** have semantic types configured, you receive bundles for those types during ingestion.
- If you implement `IngestObserver`, you start receiving events after ingestion completes.

### Event subscriptions for observers

By default, observers receive **all** ingestion events (fire hose). To subscribe to specific events only, override the `event_filter` property, or give an `event_filter` when you register the plugin. SPEC-008 adds `semantic_types` filtering so observers can react to domain-level events:

```python
from team_mind_mcp.plugins import EventFilter, IngestionEvent, IngestObserver


class AuditPlugin(IngestObserver):
    @property
    def name(self) -> str:
        return "audit_plugin"

    @property
    def event_filter(self) -> EventFilter | None:
        # Only care about architecture docs, regardless of which plugin processed them
        return EventFilter(semantic_types=["architecture_docs"])

    async def on_ingest_complete(self, events: list[IngestionEvent]) -> None:
        # Receives events where any semantic_type matches "architecture_docs"
        for event in events:
            await self._run_audit(event.uris)

    async def _run_audit(self, uris: list[str]) -> None: ...  # Your audit here
```

| Pattern | event_filter returns | What the observer receives |
|---------|---------------------|--------------------------|
| Fire hose | `None` (default) | Every event from every processor |
| Semantic type filter | `EventFilter(semantic_types=["architecture_docs"])` | Events where any semantic type matches |
| Plugin filter | `EventFilter(plugins=["java_plugin"])` | Only events from that plugin |
| Record type filter | `EventFilter(record_types=["code_signature"])` | Only events with that record type |
| Combined | `EventFilter(plugins=[...], record_types=[...], semantic_types=[...])` | Events matching all specified filters |

Semantic type filtering uses ANY-match semantics: an event passes if any of its `semantic_types` values appears in the filter's `semantic_types` list.

## Reliability Seeding

When a document is first saved, its `usage_score` in `doc_weights` is seeded to a caller-supplied or plugin-declared quality value. This is the **three-layer reliability model** introduced in SPEC-007.

### The Three Layers (highest priority wins)

| Layer | Source | How |
|-------|--------|-----|
| **1. Ingest hint** | Ingestion caller | `reliability_hint` parameter on the `ingest_documents` tool, on each `submit_structured` record, or the `ingest --reliability` CLI flag |
| **2. Plugin default** | `RecordTypeSpec.default_reliability` | Declared on the record type at plugin definition time |
| **3. Platform default** | `0.0` | Used when neither of the above is provided |

A reliability is a number from 0.0 to 1.0. A hint outside that range is refused and nothing is written, and a plugin that declares such a default is not registered.

You do not resolve these layers yourself — **the canonical `write_record` resolves the ladder** (`reliability_hint` → `spec.default_reliability` → `0.0`) and seeds `usage_score`. Declare `default_reliability` on the record type (Layer 2) and pass the caller's `bundle.reliability_hint` (Layer 1) through to `write_record`.

### How to implement it in your plugin

```python
from team_mind_mcp.file_uris import path_from_uri
from team_mind_mcp.plugins import (
    IngestionBundle,
    IngestionEvent,
    IngestProcessor,
    RecordTypeSpec,
)
from team_mind_mcp.toolkit import write_record


class MyPlugin(IngestProcessor):
    @property
    def name(self) -> str:
        return "my_plugin"

    @property
    def record_types(self) -> list[RecordTypeSpec]:
        return [
            RecordTypeSpec(
                name="my_record_type",
                description="A record produced by my plugin.",
                schema={
                    "type": "object",
                    "properties": {"content": {"type": "string"}},
                    "required": ["content"],
                },
                embed_source=["content"],
                default_reliability=0.7,  # Layer 2: plugin-declared default
            )
        ]

    async def process_bundle(self, bundle: IngestionBundle) -> list[IngestionEvent]:
        spec = next(rt for rt in self.record_types if rt.name == "my_record_type")
        spec.plugin = self.name
        doc_ids: list[int] = []
        stored_uris: list[str] = []

        for uri in bundle.uris:
            try:
                content = (
                    bundle.contents[uri] if uri in bundle.contents else _read_file(uri)
                )
            except (OSError, ValueError) as error:
                bundle.failures[uri] = str(error)  # The caller is told why.
                continue

            # write_record applies the ladder: bundle.reliability_hint (Layer 1)
            # -> spec.default_reliability (Layer 2) -> 0.0 (Layer 3), seeding
            # usage_score. No manual resolution, no initial_score plumbing.
            doc_id = write_record(
                bundle.storage,
                "my_record_type",
                {"content": content},
                uri,
                spec=spec,
                reliability_hint=bundle.reliability_hint,
                context=bundle.contexts.get(uri),
                plugin_version=self.version,
            )
            doc_ids.append(doc_id)
            stored_uris.append(uri)

        if not stored_uris:
            return []
        return [
            IngestionEvent(
                plugin=self.name,
                record_type="my_record_type",
                uris=stored_uris,
                doc_ids=doc_ids,
                semantic_types=bundle.semantic_types,
                tenant_id=bundle.tenant_id,
            )
        ]


def _read_file(uri: str) -> str:
    return path_from_uri(uri).read_text(encoding="utf-8")
```

> Under the hood `write_record` passes the resolved value as `initial_score` to `save_payload` — the mechanism below is unchanged, you just no longer wire it by hand.

### What `initial_score` does

`initial_score` seeds `usage_score` in the `doc_weights` table when the document is first created. The `signal_count` remains `0`, and the first feedback signal is added to it: a seed of 0.8 and a signal of +3 give 3.8. From then on the seed counts for less with every signal. Documents with a higher initial score rank higher in search results immediately after ingestion — before any feedback arrives.

- `initial_score=0.0` (default) — no bias; ranking is purely by vector distance.
- `initial_score=0.8` — document gets a moderate quality head start in rankings.
- `initial_score=1.0` — maximum initial boost.

### Caller-side usage

**Via MCP tool:**
```json
{
  "tool": "ingest_documents",
  "arguments": {
    "uris": ["file:///path/to/doc.md"],
    "semantic_types": ["architecture_docs"],
    "reliability_hint": 0.9
  }
}
```

**Via CLI:**
```bash
uv run team-mind-mcp ingest --reliability 0.9 /path/to/doc.md
```

## Integration Options Summary

Team Mind plugins support a wide array of integration patterns:

| Capability | Options |
|-----------|---------|
| **Interfaces** | `ToolProvider`, `IngestProcessor`, `IngestObserver` — any combination |
| **Registration** | Compile-time (hardcoded in cli.py) or runtime (via `register_plugin` MCP tool) |
| **Activation** | Available (no semantic types = idle) or enabled (specific types or `["*"]` wildcard) |
| **Routing** | Semantic type routing — processors receive only URIs for their registered semantic types |
| **Media type filtering** | Declare `supported_media_types`; only matching URIs are routed to your plugin |
| **Observation mode** | Fire hose (all events) or topic-based (filtered by plugin/record_type/semantic_type) |
| **Storage mode** | Pointer (URI reference) or embedded (`local_payload` in metadata) |
| **Idempotent ingestion** | Content hashing, plugin versioning, `IngestionContext` per URI |
| **Relevance weighting** | Decay policy per record type, feedback signals, tombstoning |
| **Reliability seeding** | Three-layer initial score (ingest hint > plugin default > 0.0), resolved inside `write_record` |
| **Document updates** | In-place or wipe-and-replace, both through `write_record` (it updates the record with the same identity, or inserts) |

## Relevance Weighting (Platform-Managed)

The platform automatically manages relevance weighting for all plugins. You don't implement scoring — the platform does it for you. Your documents gain or lose value based on AI/human feedback and time-based decay.

### What you get for free

- **Usage-based ranking**: When an AI agent or human calls `provide_feedback(doc_id, signal, tenant_id)`, the platform updates the document's score. Higher-scored documents rank higher in search results.
- **Composite scoring**: Search results are ranked by `final_rank = vector_distance - (usage_score * weight_influence * decay_factor)`, not just vector distance alone. The nearest records are ranked this way, 4 for each one returned. Filters and tombstones apply before the nearest are picked, so a search returns fewer than `limit` records only when fewer match.
- **Tombstoning**: Bad documents can be flagged out of all search results without being deleted.

### What you control: Decay policy

Declare `decay_half_life_days` on your `RecordTypeSpec` to control how fast your data's boost decays over time:

```python
RecordTypeSpec(
    name="meeting_notes",
    description="Notes from team meetings.",
    schema=meeting_notes_schema,  # mandatory, as for every record type
    decay_half_life_days=30,     # Loses half its boost every 30 days
)

RecordTypeSpec(
    name="code_signature",
    description="Function signatures from source code.",
    schema=code_signature_schema,
    decay_half_life_days=None,   # No decay — code doesn't age
)
```

- `None` (default) = no decay. Usage score stays at full value forever.
- A number = half-life in days. After that many days, the effective score is halved.
- `write_record` copies the value onto the record each time it writes it. If you change the declaration later, a stored record keeps its old half-life until it is written again. Its score and its age stay as they are, so an old record can fade a lot at once.

### How scoring works

| What | Who does it | How |
|------|-------------|-----|
| Feedback signals | AI agents / humans via `provide_feedback` MCP tool | `signal` from -5 (strongly demote) to +5 (strongly promote); 0 with `tombstone` leaves the score alone |
| Score accumulation | Platform | Signals are **averaged**: each new signal is folded into the running average proportionally |
| Decay | Platform, at query time | `effective_score = usage_score * 0.5^(days_old / half_life)` |
| Tombstone | AI agents / humans via `provide_feedback(tombstone=true)` | Document excluded from all search results, reversible |

### What if you don't care about weighting?

Don't set `decay_half_life_days`. Don't call `provide_feedback`. Don't set a reliability default or hint. Your documents get `usage_score=0.0`, `decay_factor=1.0`, and results are ranked by **pure vector distance** — identical to a system with no weighting at all.

### The `doc_weights` table

Each document except a segment parent gets one row in `doc_weights` (auto-created when the document is saved):

```
doc_weights
├── doc_id          → FK to documents
├── usage_score     → Running average of feedback signals (starts at the reliability seed, to which the first signal is added)
├── signal_count    → Number of signals received (for averaging math)
├── created_at      → When the doc was ingested
├── last_accessed   → Last feedback timestamp
├── tombstoned      → 0 or 1
└── decay_half_life_days → Copied from RecordTypeSpec at each write (nullable)
```

There is **one row per document**, not one row per feedback event. The running average is maintained via `signal_count` — no compaction or aggregation needed at scale.

### The `feedback_log` table

Each `provide_feedback` call is also kept by itself, so that you can see later why a record was promoted, demoted or hidden. The score never reads this table.

```
feedback_log
├── doc_id          → The rated record, or the one that took over its feedback
├── uri             → URI of the whole document, also when a segment was rated
├── plugin, record_type → Of the rated record
├── signal          → As given, -5 to +5
├── tombstone       → 1 hid the record, 0 showed it again, NULL neither
├── reason          → As given (nullable)
└── created_at      → When the feedback was given
```

The `list_feedback(uri, tenant_id)` tool returns the entries of a document and its segments, newest first. An entry outlives its record, so feedback on deleted text is listed too.

### Idempotent ingestion (content hashing & plugin versioning)

When the pipeline hands your processor a bundle, it provides an `IngestionContext` for each URI in `bundle.contexts[uri]`. It tells your processor what is already stored under **that exact URI**: `is_update`, `previous_doc_ids`, `previous_content_hash`, `previous_plugin_version`, and `plugin_version_changed`. The platform can't tell whether the content changed, because only your plugin reads it, so `content_changed` is `None`: comparing is your job.

What to do depends on how many records a source yields.

**One record per source:** just write it. `write_record` updates the record already stored for the URI, so nothing is duplicated and its score is kept:

```python
for uri in bundle.uris:
    content = bundle.contents[uri] if uri in bundle.contents else _read_file(uri)
    write_record(
        bundle.storage, "my_type",
        {"content": content},
        uri,
        spec=spec,
        reliability_hint=bundle.reliability_hint,
        context=bundle.contexts.get(uri),
        plugin_version=self.version,
    )
```

**Several records per source:** use a parent with segments (see [Working with Segments](#working-with-segments-spec-011)). The parent row sits at the source's own URI, so its context finds it, and it holds a hash of the raw source. That is what lets you skip unchanged sources. For a plugin that reads without `await`:

```python
from team_mind_mcp.embedding import content_hash

for uri in bundle.uris:
    content = bundle.contents[uri] if uri in bundle.contents else _read_file(uri)
    source_hash = content_hash(content)

    ctx = bundle.contexts.get(uri)
    if ctx and ctx.is_update:
        if ctx.previous_content_hash == source_hash and not ctx.plugin_version_changed:
            continue  # Nothing changed — skip re-embedding

    # One step: until the new version is stored whole, the old one stays.
    with bundle.storage.transaction():
        # The number of segments may differ, so wipe and start fresh.
        # Deleting the parent deletes its segments too.
        bundle.storage.delete_by_uri(uri, plugin=self.name, record_type="document_source")
        # Then save_parent(...) and one write_record per segment: see
        # "Creating parents and segments". To keep the ratings, see
        # "Keeping feedback when segments are replaced".
```

> **If your plugin awaits while it reads,** another ingestion of the same source can finish in the meantime, and the context no longer tells the truth. After the last `await`, look up what is stored with `bundle.storage.lookup_existing_docs(uri, self.name, "document_source")` and decide by the `content_hash` and `plugin_version` of those rows. MarkdownPlugin does this, because it waits for web pages. Another program, such as the command line, can store the source at any moment. To avoid replacing it with the same thing, look once more inside the `transaction()`, where nobody else can write.

> **Give others a turn.** While your transaction runs, no other program can write. After each source that you read yourself, `await bundle.storage.let_others_write()`. It pauses only when a large batch has been writing for a while. Handle the texts in `bundle.contents` last and without an `await`, or a newer text that arrives in between is replaced by the older one.

> **Which hash is it?** For a parent, `previous_content_hash` is whatever you stored on it, so a hash of the raw source works. For a record written by `write_record` it is a hash of the stored payload, so don't compare it with a hash of the raw source.

**Plugin decision matrix** (for a parent with segments):

| `is_update` | Source hash changed | `plugin_version_changed` | Typical action |
|-----------|----------------|-----------------|----------------|
| false | N/A | N/A | Fresh insert |
| true | no | false | Skip (nothing changed) |
| true | yes | false | Wipe and replace |
| true | no | true | Wipe and replace (your logic changed) |
| true | yes | true | Wipe and replace |

**Declaring your plugin version:**

```python
class MyPlugin(IngestProcessor):
    @property
    def version(self) -> str:
        return "1.0.0"  # Bump when your processing logic changes
```

Default is `"0.0.0"`. Pass it as `plugin_version=self.version` to `write_record` and `save_parent`: it is stored with the record, and the next ingestion compares it with your current version. A record written without it is stored as `"0.0.0"`, so a plugin with a real version sees `plugin_version_changed` every time.

### Updating and replacing documents

**Update a record in place** (keeps its `doc_id` and score) by writing to the same URI again:
```python
doc_id = write_record(
    bundle.storage, "my_type",
    {"chunk": "updated content", "version": 2},
    uri,
    spec=spec,
    context=bundle.contexts.get(uri),
    plugin_version=self.version,
)
```

**Wipe and re-ingest** when the number of records per source can change. Delete the parent, then write the parent and its segments again as in [Creating parents and segments](#creating-parents-and-segments), all in one `transaction()`:
```python
with bundle.storage.transaction():
    bundle.storage.delete_by_uri(
        uri="file:///doc.md",
        plugin=self.name,
        record_type="document_source",   # the parent; its segments go with it
    )
    ...  # New segments start from the reliability seed, not from the old scores.
```

This also forgets the ratings, and brings back what a user has hidden. If your users would be surprised by that, see [Keeping feedback when segments are replaced](#keeping-feedback-when-segments-are-replaced).

If anything inside the block raises, or the process stops, none of it happened and the old version is still there. Read, parse and `await` before the block, never inside it: other work would run in the meantime, and its writes would become part of your step.

`delete_by_uri` matches one exact URI, plugin and record type, so it won't touch another plugin's data for the same URI. It also won't find segments by their source's URI: `file:///doc.md` and `file:///doc.md#chunk-0` are different URIs, and only the parent link connects them. Deletion removes the document, vector, and weight rows together. The `feedback_log` entries stay.

**Which to use:** If your records have stable identities (e.g., a user preference by ID), write to the same URI and let `write_record` update in place. If the document's structure changes on update (paragraphs added/removed), use wipe-and-replace.

> **Prefer `write_record`.** The lower-level `save_payload` / `update_payload` on `StorageAdapter` bypass schema validation, embedding, hashing, and reliability seeding — they are `write_record`'s internals, reserved for framework-internal use. Parent containers use `save_parent` (below). Plugin record writes should always go through `write_record`.

### Score averaging (not additive)

Scores use a **cumulative moving average**, not simple addition. Each new signal is averaged into the existing score proportionally:

```
new_count = old_count + 1
new_score = old_score + (signal - old_score) / new_count
```

This means:
- After 100 signals of +5, the average is 5.0
- One person comes along and gives -5 → average becomes ≈ 4.9 (barely moves)
- An average of signals always stays within [-5, +5] (the signal range)
- Every signal gets proportional weight — early signals and late signals are treated fairly

The `doc_weights` table tracks `signal_count` alongside `usage_score` to maintain the running average.

The first signal is added to a record's reliability seed: `new_score = seed + signal`. After `n` signals the score is their average plus `seed / n`. So of two records with the same feedback, the one with the higher seed never ranks lower, and the seed fades as signals arrive. The sum is held within [-5, +5] too, so a first signal of +5 already reaches the top and leaves nothing of the seed.

### URIs for embedded content

When storing content in embedded mode (`local_payload`), the URI is just a **string identifier** — it doesn't need to point to a real file or URL. Use any scheme that makes sense for your data:

```python
# These are all valid URIs for embedded content:
"user://preferences/hiking"
"chat://session-123/msg-5"
"virtual://generated-summary-42"
"api://weather/2026-03-25"
```

The URI serves as a logical identifier for `delete_by_uri` and `get_full_document` lookups regardless of storage mode. `get_full_document` answers only for a URI that something was ingested under, and refuses any other.

Several things can be stored under one URI, and the reply holds all of them, each in a content block of its own:

- **The document's text** comes first, once. It is the text that was last sent in with `ingest_documents`, or else the live source of a `file:` or `http(s):` URI. It answers for every record that a registered `IngestProcessor` stored from the URI (any record type that isn't `submittable`) without keeping a text of its own.
  - A text that was sent in is whole, so it includes passages that have been tombstoned since, as a live source does.
  - The live source isn't read if every plugin that ingested it keeps a `local_payload`. If the source is gone, the call returns an error, or says so beside what is left. A `file:` URI with a `#fragment` names a part of a file, so it isn't read.
- **Every other record** follows. It gives its `local_payload`, or else the whole record with its segments, as JSON. If your processor writes a `submittable` type, give its records a `local_payload`.

Texts that are the same come back once. A `file:` URI also finds what is stored under its canonical address (`%20` for a space, and no `..` or linked folder in the path), and that comes first. If nothing is stored under the address of a part of a file or web page (`#part`), the document that it is a part of is looked up. Ingesting such an address without a text stores the whole file or page. A text sent in under it stays a document of its own, next to the file's. A tombstoned record is left out while anything else is stored there.

When there is no text to send back for a document (`service://billing`), its records come back as JSON too.

A segment with a URI of its own gives its own `local_payload`, if it has one and hasn't been tombstoned. Otherwise the document that the segment belongs to answers. If segments of several documents share the URI, each of those documents answers in the same way.

`semantic_search`, `retrieve_documents` and `get_document_segments` leave these texts out of the metadata they return, so that a list never holds whole documents. Keep what a search result should show in a field of its own. The `StorageAdapter` methods do return the texts, so a tool of yours that lists records should pass them through `without_full_text` from `team_mind_mcp.search` first.

> **Upgrading:** text that was sent in under a `file:` or `http(s):` URI before the pipeline kept such texts has no stored copy, so the live source is read. Send the text in again to store it.

#### Reading across tenants

`semantic_search` and `retrieve_documents` look in every tenant, or only in the ones that `tenant_ids` lists. A tenant that doesn't exist holds nothing, so naming one is not an error. Each result has a `tenant_id`.

An `id` and a `uri` are unique only within a tenant, so pass a result's `tenant_id` on to `get_full_document`, `get_document_segments`, `provide_feedback` or `list_feedback`. The two feedback tools require it, because the same `id` can be another document in another tenant. The other two use the default tenant when none is given.

If your own tool searches, `search_tenants` from `team_mind_mcp.search` does the same, and returns what `semantic_search` shows. There, `score` is the distance and `usage_score` is the record's score:

```python
found = await search_tenants(
    self._tenants,
    arguments.get("query"),  # None ranks the records by their score
    limit=limit,
    tenant_ids=arguments.get("tenant_ids"),
    filters=SearchFilters(plugins=["my_plugin"]),
)
```

To ask the tenants something else, use `ask_tenants`. It returns each record with its tenant's id, one tenant after the other, and leaves the ranking to you:

```python
found = await ask_tenants(
    self._tenants,
    lambda records: records.find_best_rated(limit=limit),
    arguments.get("tenant_ids"),
)
found.sort(key=lambda each: each.record.score_left, reverse=True)
```

A tenant whose data can't be read is left out with a warning in the log, if another tenant has results. If nothing was found and a tenant couldn't be read, the call is an error.

### Chunks are a plugin concept, not a core concept

How to split a source is your plugin's business. The platform doesn't know or care whether a row in the `documents` table represents a whole file, a paragraph, a sentence, or a function signature. What it does know is which rows belong together: a plugin that splits a source stores a parent row and links the pieces to it as segments. The parent has no vector and no weight, deleting it deletes its segments, and the segments can be read as a group. See [Working with Segments](#working-with-segments-spec-011).

## Working with Segments (SPEC-011)

SPEC-011 (ADR-009) formalizes the **parent-child relationship** for plugins that split a logical document into multiple independently-weighted rows. This pattern is called **document segmentation**.

### When to use segments

Use segments when your plugin splits a single logical source (a file, a user profile, an API response) into multiple independently-searchable and independently-ratable rows. Examples:

- A markdown file split into paragraph-level chunks
- A user's travel preferences stored as individual interest atoms
- A code file parsed into per-function signature rows

If your plugin stores one row per source, you don't need segments — standalone documents (`parent_id = NULL`) are unchanged.

### Parent-child hierarchy

```mermaid
graph TD
    P["Parent Document\n(record_type=markdown_source)\nno vector, no weight"]
    C1["Segment 0\n(record_type=markdown_chunk)\nuri=file://doc.md#chunk-0"]
    C2["Segment 1\n(record_type=markdown_chunk)\nuri=file://doc.md#chunk-1"]
    P --> C1
    P --> C2
```

- **Parent document**: Has a URI, record type, and metadata. No vector embedding — it is not searchable in KNN. No `doc_weights` row — its score is derived from its children's aggregate.
- **Segments (children)**: Each has its own URI, vector embedding, and weight. These are the units of retrieval and rating. `parent_id` links them back to the parent.

### Ingestion flow with segments

```mermaid
sequenceDiagram
    participant Plugin
    participant Storage as StorageAdapter
    participant DB as Per-Tenant SQLite

    Note over Plugin: validate_record(parent_payload, spec.schema)
    Note over Plugin: embed_in_background(chunks)
    Note over Plugin: transaction() begins
    Plugin->>Storage: save_parent(uri, record_type, metadata, content_hash=source_hash)
    Storage->>DB: INSERT into documents (no vector, no weight)
    DB-->>Storage: parent_id
    Storage-->>Plugin: parent_id

    loop For each chunk (in order)
        Plugin->>Storage: write_record(uri#chunk-N, payload, spec, parent_id=...)
        Note over Storage: validate + hash + seed
        Storage->>DB: INSERT documents + vec_documents + doc_weights
        DB-->>Storage: segment_id
        Storage-->>Plugin: segment_id
    end

    Note over Plugin: transaction() ends, and everything is stored at once
    Plugin-->>Plugin: Emit IngestionEvent per record_type
```

### Creating parents and segments

```python
from team_mind_mcp.embedding import embed_in_background
from team_mind_mcp.toolkit import validate_record, write_record, RecordValidationError

source_spec = next(rt for rt in self.record_types if rt.name == "document_source")
chunk_spec = next(rt for rt in self.record_types if rt.name == "document_chunk")
chunk_spec.plugin = self.name

# PARENT — the deliberate exception. A parent has no vector and no weight row,
# so it is NOT written through write_record (which always creates a weight row).
# Validate the payload against the schema yourself, then call save_parent.
parent_payload = {"source_uri": uri, "chunk_count": len(chunks)}
errors = validate_record(parent_payload, source_spec.schema)
if errors:
    raise RecordValidationError("document_source", errors)

# Embed before the transaction, which would keep other programs from writing.
vectors = await embed_in_background(chunks)

with bundle.storage.transaction():
    parent_id = bundle.storage.save_parent(
        uri=uri,
        plugin=self.name,
        record_type="document_source",
        metadata=parent_payload,
        content_hash=source_hash,      # of the raw source, for change detection
        plugin_version=self.version,
    )

    # SEGMENTS — normal records: go through write_record (validate + store the
    # vector + hash + reliability + weight row). No raw save_payload.
    segment_ids = [
        write_record(
            bundle.storage, "document_chunk",
            {"chunk": chunk},
            f"{uri}#chunk-{i}",
            spec=chunk_spec,           # declares embed_source=["chunk"]
            parent_id=parent_id,       # links segment to parent
            reliability_hint=bundle.reliability_hint,
            plugin_version=self.version,
            vector=vector,
        )
        for i, (chunk, vector) in enumerate(zip(chunks, vectors))
    ]
```

> **Write a source in one `transaction()`.** The parent's hash marks the source as done. If a segment failed after the parent was stored, the next ingestion would see an unchanged source and skip it, so the missing content would never arrive. In one transaction, the parent and all its segments are stored together or not at all.

`save_parent` creates a document row with no vector and no weight entry. It returns the `doc_id` for segments to reference via `parent_id`. **The parent is the one case that legitimately skips `write_record`** — it has no vector or weight to write — but its payload is still schema-validated via `validate_record` first. `save_parent` doesn't check it, so don't leave that call out. Every other write goes through `write_record`.

### Wipe-and-replace with segments

When re-ingesting an existing source, delete by the parent's URI — the platform cascades the deletion to all child segments:

```python
with bundle.storage.transaction():
    # Target the parent — cascade delete handles children
    bundle.storage.delete_by_uri(uri, plugin=self.name, record_type="document_source")
    # Then as normal: create a new parent, then new segments.
```

### Keeping feedback when segments are replaced

The new segments are new records, so they would start without the ratings of the old ones, and hidden text would come back. Read the feedback before you delete the old segments, find each old piece in the new version with `match_pieces`, and give its feedback to the new segment:

```python
from team_mind_mcp.revisions import match_pieces

with bundle.storage.transaction():
    old_segments = bundle.storage.read_segment_feedback(
        uri, plugin=self.name, record_type="document_source"
    )
    bundle.storage.delete_by_uri(uri, plugin=self.name, record_type="document_source")
    # Create the parent and its segments as shown above, one for each of chunks.
    ...

    old_chunks = [segment["metadata"]["chunk"] for segment in old_segments]
    for segment_id, match in zip(segment_ids, match_pieces(old_chunks, chunks)):
        feedback = None if match is None else old_segments[match]["feedback"]
        if feedback:
            bundle.storage.restore_feedback(segment_id, feedback)
```

`match_pieces` finds a piece with the same text wherever it moved to. An edited one is the old piece that it has the most words in common with, if that is at least half of them. A piece that was rewritten further counts as new. When a piece was split, its feedback goes to the part that shares the most words with it.

Removing a piece and adding a similar one looks the same as an edit, for example when the line about one endpoint gives way to a line about another. The new piece then takes over the feedback, and is hidden if the old one was.

A segment that was never rated or hidden has no feedback to keep, so it takes the starting score of the new ingestion. The age that decay counts from starts again for every new segment.

`restore_feedback` also makes the old segment's `feedback_log` entries point to the new one, also when that belongs to a document with another URI. The entries of a segment without a match keep its old `doc_id`.

MarkdownPlugin does this for its paragraphs.

### Backward compatibility

`parent_id` defaults to `NULL`. Plugins that do not use segments are completely unaffected — their rows are standalone documents and all existing query behavior is unchanged. Segments are opt-in.

### Segment navigation

Search results include a `parent_id` field. When `parent_id` is non-null, the client knows the result is a segment. A plugin reads the parent and its segments with `await storage.documents_at(uri)`, where the URI is that of the document or of any of its segments. Each `Document` has its `segments`, without the tombstoned ones, and their `average_score`. Clients reach the same view through the bundled `get_document_segments` tool, which takes the `uri` of a document or of any of its segments.

```mermaid
sequenceDiagram
    participant Client as AI Client
    participant Search as semantic_search
    participant Tool as get_document_segments
    participant Storage as StorageAdapter

    Client->>Search: semantic_search(query="hiking trails")
    Search-->>Client: [{id: 57, parent_id: 42, tenant_id: "user-123", uri: "...#chunk-2", ...}]

    Note over Client: parent_id is non-null — this is a segment

    Client->>Tool: get_document_segments(uri="...#chunk-2", tenant_id="user-123")
    Tool->>Storage: documents_at("...#chunk-2")
    Storage-->>Tool: [Document(id=42, segments=[...])]
    Tool-->>Client: {parent: {id: 42, uri, metadata, aggregate_score}, segments: [{id: 55, ...}, {id: 56, ...}, {id: 57, ...}]}

    Note over Client: Full context: parent metadata + all siblings in insertion order
```

### Segment ordering

`documents_at` returns segments in **insertion order** — the order you called `write_record` for each segment is the order they are returned.

**Mechanism:** Each segment row gets an `INTEGER PRIMARY KEY AUTOINCREMENT` id. `documents_at` queries with `ORDER BY id`, which maps directly to insertion sequence. Because each `write_record` completes its underlying INSERT before the next begins, ids increase monotonically and preserve call order.

**Contrast with searches:** these return segments ranked by relevance or by score — not by their positional order within the parent. Use `documents_at` when positional order matters (e.g., reconstructing a document from ordered paragraph chunks).

## Discovery: How Others Find Your Data

AI clients can call the `list_record_types` MCP tool to discover what's available:

```json
// list_record_types(plugins=["travel_plugin"])
[
  {
    "plugin": "travel_plugin",
    "name": "interest",
    "description": "A user's stated travel interest or preference.",
    "schema": {
      "type": "object",
      "properties": {"category": {"type": "string"}, "sentiment": {"type": "string"}},
      "required": ["category"]
    },
    "submittable": false
  },
  {
    "plugin": "travel_plugin",
    "name": "dest_info",
    "description": "Information about a travel destination.",
    "schema": {
      "type": "object",
      "properties": {"name": {"type": "string"}, "region": {"type": "string"}},
      "required": ["name"]
    },
    "submittable": true
  }
]
```

This makes the knowledge base self-describing. An AI agent can ask "what data exists?" and adapt its queries. Each entry carries its full JSON Schema and a `submittable` flag — a caller reads the schema of a `submittable` record type to know exactly what payload `submit_structured` will accept (see [Authoring a Submittable Record Type](#authoring-a-submittable-record-type-structured-push)).

## Reference

| Document | What it covers |
|----------|---------------|
| [ADR-002: Plugin Architecture](ADRs/ADR-002-plugin-architecture.md) | Three interfaces, two-phase pipeline, dual-mode storage, design rationale |
| [ADR-001: Plugin-Scoped Record Types](ADRs/ADR-001-plugin-scoped-record-types.md) | Record type namespacing, cross-plugin queries, schema contracts |
| [SPEC-001: Core Engine](../../specs/SPEC-001-core-engine/design.md) | MCP gateway, storage adapter, ingestion pipeline internals |
| [SPEC-002: Plugin Data Schema](../../specs/SPEC-002-plugin-data-schema/design.md) | RecordTypeSpec model, scoped queries, discovery tool |
| [SPEC-003: Ingestion Interface Split](../../specs/SPEC-003-ingestion-interface-split/design.md) | IngestProcessor/IngestObserver split, IngestionEvent, two-phase pipeline |
| [ADR-003: Relevance Weighting](ADRs/ADR-003-relevance-weighting.md) | Scoring model, decay policy, tombstoning, signal design |
| [SPEC-004: Relevance Weighting](../../specs/SPEC-004-relevance-weighting/design.md) | doc_weights table, feedback tool, composite scoring, spike results |
| [ADR-004: Idempotent Ingestion](ADRs/ADR-004-idempotent-ingestion.md) | Content hashing, plugin versioning, IngestionContext, decision matrix |
| [SPEC-005: Idempotent Ingestion](../../specs/SPEC-005-idempotent-ingestion/design.md) | Schema changes, pipeline integration, MarkdownPlugin optimization |
| [ADR-005: Plugin Lifecycle](ADRs/ADR-005-plugin-lifecycle.md) | Dynamic registration, event subscriptions, persistent state |
| [SPEC-006: Plugin Lifecycle](../../specs/SPEC-006-plugin-lifecycle/design.md) | EventFilter, persistence table, MCP tools, startup recovery |
| [ADR-007: Three-Type Model & Semantic Routing](ADRs/ADR-007-semantic-type-routing.md) | Three-type model, semantic type routing, available vs enabled, record type rename |
| [SPEC-007: Reliability Seeding](../../specs/SPEC-007-reliability-seeding/design.md) | Three-layer reliability model, initial_score seeding, ingest hint propagation |
| [ADR-008: Multi-Tenancy & Metadata Search](ADRs/ADR-008-multi-tenancy-metadata-search.md) | Required tenancy, metadata search via json_extract, cross-tenant query model, structural vs metadata fields |
| [ADR-009: Document Segments](ADRs/ADR-009-document-segments.md) | Parent-child hierarchy, segment model, aggregate scoring, `save_parent` |
| [ADR-010: Tenant Sharding](ADRs/ADR-010-tenant-sharding.md) | File-level sharding, TenantStorageManager, scatter-gather, KNN correctness rationale |
| [SPEC-010: Multi-Tenancy & Metadata Search](../../specs/SPEC-010-multi-tenancy-metadata-search/design.md) | Implementation details: TenantStorageManager, per-tenant lifecycle, ingestion routing, metadata filters |
| [ADR-011: Structured Ingestion Contracts](ADRs/ADR-011-structured-ingestion-contracts.md) | JSON Schema IDL, canonical `write_record`, mandatory schemas, `submit_structured`, `metadata` 1:1, raw content by value |
| [SPEC-012: Structured Ingestion Contracts](../../specs/SPEC-012-structured-ingestion-contracts/design.md) | Validated push endpoint, `write_record` toolkit, `submittable`/`embed_source`, batch semantics, MarkdownPlugin compliance |
| [System Overview](system-overview.md) | High-level architecture and design philosophy, including tenant sharding diagrams |
