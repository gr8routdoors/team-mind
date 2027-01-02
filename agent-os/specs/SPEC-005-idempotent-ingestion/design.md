# SPEC-005: Idempotent Ingestion — Design

> **Since SPEC-013,** everything is stored and found through an interface. The storage calls and classes named here are those of the time. SPEC-013 lists [what each of them became](../SPEC-013-storage-interface/design.md#what-each-of-the-earlier-calls-became).

## Overview

This spec makes ingestion context-aware by providing processors with information about previously-ingested content for each URI. The platform looks up what is stored under each URI, and passes it to processors as a structured `IngestionContext`, so they can make intelligent re-ingestion decisions. It never reads the content. The processor does, so finding out whether it changed is the job of the processor.

## Components

| Component | Type | Change |
|-----------|------|--------|
| documents table | Storage | **Extended** — `content_hash` and `plugin_version` columns. |
| IngestProcessor | Plugin Interface | **Extended** — Optional `version` property. `process_bundle` receives `IngestionContext` per URI. |
| IngestionContext | Data Model | **New** — Per-URI context: is_update, plugin_version_changed, previous_doc_ids, and the content hash and plugin version stored last time. |
| IngestionPipeline | Event Loop | **Extended** — URI lookup before the bundles go to the processors. |
| StorageAdapter | Abstraction | **Extended** — `save_payload` accepts `content_hash` and `plugin_version`. Lookup method for existing docs by URI. |
| MarkdownPlugin | Plugin | **Updated** — Skips unchanged content. It looks up its stored hash and version itself just before it writes, because the context can be out of date once a web page has been read. |

## Data Model

### Schema additions

```sql
ALTER TABLE documents ADD COLUMN content_hash TEXT;
ALTER TABLE documents ADD COLUMN plugin_version TEXT DEFAULT '0.0.0';

CREATE INDEX idx_documents_uri_plugin_record_type ON documents(uri, plugin, record_type);
```

`write_record` stores a hash of the payload. For a parent document, the plugin chooses the hash: MarkdownPlugin stores one of the source text.

### IngestionContext

```python
@dataclass
class IngestionContext:
    uri: str
    is_update: bool = False                    # True if the plugin has rows of any of its record types under the URI
    content_changed: bool | None = None        # Always None from the pipeline, which doesn't read the content
    plugin_version_changed: bool = False       # True if current plugin version != stored version
    previous_doc_ids: list[int] = field(default_factory=list)  # IDs of those rows
    previous_content_hash: str | None = None   # Hash stored on the last of those rows
    previous_plugin_version: str | None = None # Version stored on the last of those rows
```

### IngestProcessor version property

```python
class IngestProcessor(ABC):
    @property
    def version(self) -> str:
        """Plugin version. Override to declare. Used for version-aware re-ingestion."""
        return "0.0.0"
```

## Data Flow

### Ingestion with context

```
1. Pipeline receives URIs
2. `find_sources` expands and validates URIs
3. For each enabled processor and each URI it takes, pipeline queries StorageAdapter:
   - "Do docs exist for this URI + plugin + any record type the processor declares?"
   - If yes: fetch id, content_hash and plugin_version from existing rows
4. Pipeline builds IngestionContext per (URI, processor) pair
5. Phase 1: Hand each processor its own bundle, with its contexts
   - Processor receives: bundle.uris AND bundle.contexts[uri]
   - Processor reads the content and compares its hash with the stored one. This
     needs a stored hash of the content: `write_record` stores one of the payload
   - Processor decides: skip, re-process, wipe-replace, or surgical update
6. Phase 2: Broadcast events to observers (unchanged)
```

### Plugin decision matrix

The plugin finds out itself whether the content changed.

| is_update | content changed | plugin_version_changed | Typical action |
|-----------|----------------|-----------------|----------------|
| false | N/A | N/A | Fresh insert (new content) |
| true | no | false | Skip (nothing changed) |
| true | yes | false | Wipe and replace (content updated) |
| true | no | true | Re-process (plugin logic changed) |
| true | yes | true | Wipe and replace (both changed) |

MarkdownPlugin carries feedback over when it wipes and replaces: a paragraph that is still there, moved or edited, keeps its score and stays hidden if it was. See "Keeping feedback when segments are replaced" in the plugin developer guide.

## API Changes

### StorageAdapter

```python
def save_payload(
    self, uri, metadata, vector, plugin, record_type,
    parent_id=None,
    decay_half_life_days=None,
    content_hash: str | None = None,
    plugin_version: str = "0.0.0",
    # More fields of the row follow: see src/team_mind_mcp/storage/sqlite/adapter.py
) -> int:

def lookup_existing_docs(
    self, uri: str, plugin: str, record_type: str
) -> list[dict]:
    """Returns existing doc info: [{id, content_hash, plugin_version}, ...]"""
```

### IngestionBundle (extended)

```python
@dataclass
class IngestionBundle:
    uris: list[str]
    events: list[IngestionEvent] = field(default_factory=list)
    contexts: dict[str, IngestionContext] = field(default_factory=dict)
    # Later specs add more fields: see src/team_mind_mcp/plugins.py
```

## Execution Plan

### Task 1: Schema & Storage
- Add `content_hash` and `plugin_version` columns to documents table (with migration).
- Update `save_payload` to accept and store both.
- Add `lookup_existing_docs` method.
- *Stories:* STORY-001

### Task 2: Plugin Version Property
- Add optional `version` property to `IngestProcessor`.
- Default to `"0.0.0"`.
- *Stories:* STORY-002

### Task 3: IngestionContext
- Define dataclass.
- Build context generation logic (URI lookup).
- *Stories:* STORY-003

### Task 4: Pipeline Integration
- Update `IngestionPipeline.ingest()` to build contexts before Phase 1.
- Attach contexts to each processor's bundle.
- *Stories:* STORY-004

### Task 5: MarkdownPlugin Optimization
- Skip unchanged content.
- Pass content_hash and version on save.
- *Stories:* STORY-005

### Task 6: Documentation
- Update plugin developer guide with ingestion context, decision matrix, version property.
- *Stories:* STORY-006
