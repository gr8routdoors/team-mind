# SPEC-003: Ingestion Interface Split — Design

## Overview

This spec splits `IngestListener` into `IngestProcessor` and `IngestObserver`, introduces `IngestionEvent`, and updates the pipeline to two-phase execution.

## Components

| Component | Type | Change |
|-----------|------|--------|
| IngestionEvent | Data Model | **New** — Structured event describing what a processor wrote. |
| IngestProcessor | Plugin Interface | **Renamed** from IngestListener. `process_bundle()` now returns `list[IngestionEvent]`. |
| IngestObserver | Plugin Interface | **New** — ABC with `on_ingest_complete(events)` for post-ingestion reactions. |
| PluginRegistry | Core Manager | **Extended** — Tracks `_ingest_observers` separately from `_ingest_processors`. |
| IngestionPipeline | Event Loop | **Extended** — Two-phase: process (collect events) → observe (broadcast events). |
| MarkdownPlugin | Plugin | **Migrated** — Implements IngestProcessor (renamed), returns IngestionEvents. |
| Plugin Developer Guide | Documentation | **Updated** — Describes all three interfaces. |

## Data Model

### IngestionEvent

```python
@dataclass
class IngestionEvent:
    plugin: str          # Which processor wrote the data
    record_type: str     # What record type was written
    uris: list[str] = field(default_factory=list)            # Which source URIs were processed
    doc_ids: list[int] = field(default_factory=list)         # IDs of the document rows written
    semantic_types: list[str] = field(default_factory=list)  # Those of the ingestion (SPEC-008)
    tenant_id: str = "default"                               # Whose data it is (SPEC-010)
```

## Interface Changes

### IngestProcessor (renamed from IngestListener)

```python
class IngestProcessor(ABC):
    @property
    @abstractmethod
    def name(self) -> str: ...

    @property
    def version(self) -> str:  # SPEC-005
        return "0.0.0"

    @property
    def supported_media_types(self) -> list[str] | None:  # SPEC-008. None = all
        return None

    @property
    def record_types(self) -> List[RecordTypeSpec]:
        return []

    async def process_bundle(self, bundle: Any) -> list:
        """Takes an IngestionBundle and returns the IngestionEvents."""
        return []
```

### IngestObserver (new)

```python
class IngestObserver(ABC):
    @property
    @abstractmethod
    def name(self) -> str: ...

    @property
    def event_filter(self) -> EventFilter | None:
        """Optional: filter which events this observer receives. None = all events (fire hose).
        See SPEC-006 for EventFilter details and filtered broadcast implementation."""
        return None

    async def on_ingest_complete(self, events: list) -> None:
        """Takes the IngestionEvents."""
        pass
```

## Pipeline Flow

```
Phase 1 — Processing:
  one IngestionBundle for each IngestProcessor that is enabled for the semantic types,
  with the URIs whose media type it takes (SPEC-008) → run them with asyncio.gather
  → each returns list[IngestionEvent]
  → pipeline flattens all events into one list

Phase 2 — Observation (filtered, per observer):
  for each IngestObserver:
    event_filter = the one given at registration, or else the observer's own
    if event_filter is None → all events broadcast (fire hose)
    else → filter events by plugin/record type/semantic type, broadcast only matching,
           and skip the observer if none match
  → filtered events broadcast via asyncio.gather
  → each observer reacts to events it cares about
```

## Execution Plan

### Task 1: IngestionEvent
- Define dataclass in `plugins.py`.
- *Stories:* STORY-001

### Task 2: Rename IngestListener → IngestProcessor
- Rename ABC in `plugins.py`.
- Update `process_bundle()` return type to `list[IngestionEvent]`.
- Update PluginRegistry internal collections.
- Update MarkdownPlugin to return events.
- Update all existing tests.
- *Stories:* STORY-002

### Task 3: IngestObserver Interface
- Define ABC in `plugins.py`.
- Add observer tracking to PluginRegistry.
- *Stories:* STORY-003

### Task 4: Two-Phase Pipeline
- Update `IngestionPipeline.ingest()` to collect events from Phase 1.
- Add Phase 2: broadcast events to observers.
- *Stories:* STORY-004

### Task 5: Documentation
- Update plugin developer guide, system overview, ADR-002, README.
- *Stories:* STORY-005
